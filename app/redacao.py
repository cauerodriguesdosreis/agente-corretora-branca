"""O texto que a IA escreve: acolher, ou responder ao que o lead perguntou, só com os dados do turno.

A IA escreve um pedaço curto da resposta (app/prompts/resposta.md); a próxima
pergunta é texto fixo, que o código põe depois. Antes de sair, o texto passa por:

1. conferência no código: texto inteiro, sem número que não esteja nos dados e
   sem quebrar as travas do check_outbound (app/guardrails.py);
2. uma revisão curta pela IA (app/prompts/revisao.md), que procura promessa de
   crédito, valor, prazo, compromisso e o que não está nos dados.

Reprovado, a IA escreve mais uma vez, sabendo o motivo; reprovado de novo,
RascunhoReprovado: a conversa passa para a corretora.

Falha do provedor (LimiteDoProvedor, openai.APIError) sobe para quem chama.
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import openai

from app import roteiro
from app.dados import Agenda, consultar_documentos, consultar_regioes
from app.guardrails import check_outbound
from app.legibilidade import sem_perguntas, texto_quebrado
from app.llm import ClienteLLM, RespostaIncompleta
from app.privacidade import remover_cpf
from app.prompts import fatos, prompt_da_resposta, prompt_da_revisao

TENTATIVAS = 2
MAX_BALOES = 2
MAX_FALA_DO_AGENTE = 900
# O raciocínio do modelo conta nos dois limites.
MAX_TOKENS_DA_RESPOSTA = 1000
MAX_TOKENS_DA_REVISAO = 600

SEM_PROBLEMA = "nenhum"
PROBLEMAS = {
    "credito": "promete ou dá a entender aprovação de crédito",
    "valor": "fala de valor",
    "prazo": "fala de prazo que não está nos Dados",
    "compromisso": "assume um compromisso em nome da corretora",
    "fora_dos_dados": "afirma algo que não está nos Dados",
}
# Regras que o código confere, no log e no motivo que volta para a IA.
QUEBRADO, NUMERO, TRAVA, VAZIO = "texto_quebrado", "numero_fora_dos_dados", "trava", "resposta_vazia"
FORMATO, REVISAO_INVALIDA = "sem_chamada_valida", "revisao_invalida"
_MOTIVOS = {
    QUEBRADO: "o texto veio quebrado",
    NUMERO: "tem número que não está nos Dados",
    TRAVA: "fala de valor, prazo ou promessa de crédito",
    VAZIO: "não tem texto nem sem_dado",
    FORMATO: "veio sem uma chamada válida de responder",
    REVISAO_INVALIDA: "não pôde ser conferido, escreva mais simples",
}

RESPONDER = {
    "type": "function",
    "function": {
        "name": "responder",
        "description": "Entrega o pedaço da resposta ao lead.",
        "parameters": {
            "type": "object",
            "properties": {
                "texto": {"type": "string", "description": "O texto para o lead, ou vazio."},
                "sem_dado": {"type": "boolean", "description": "Falta nos Dados a resposta a algo que ele perguntou."},
            },
            "required": ["texto", "sem_dado"],
        },
    },
}
REVISAR = {
    "type": "function",
    "function": {
        "name": "revisar",
        "description": "Diz se a mensagem pode ir para o cliente.",
        "parameters": {
            "type": "object",
            "properties": {"problema": {"type": "string", "enum": [SEM_PROBLEMA, *PROBLEMAS]}},
            "required": ["problema"],
        },
    },
}

_LINHA_EM_BRANCO = re.compile(r"\n\s*\n")
_PARENTESE = re.compile(r"[ \t]*\([^()\n]*\)")
# Hífens e espaços especiais e caracteres invisíveis que alguns modelos usam.
# O U+200D fica: é ele que junta emojis.
_TROCAS = str.maketrans(
    {"\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u2009": " ", "\u202f": " ", "\u200b": None, "\u2060": None, "\ufeff": None}
)
# Um número inteiro, com o "%": "1002", "04763-280", "24", "100%".
_NUMERO = re.compile(r"\d+(?:[.,:/-]\d+)*(?:\s*%)?")
_TIPOS_POR_VINCULO = {"clt": ("CLT",), "autonomo": ("Autonomo",), "informal": ("Autonomo",)}


@dataclass(frozen=True)
class Escrita:
    baloes: tuple[str, ...]
    # Falta nos dados a resposta a algo que ele perguntou.
    sem_dado: bool = False


class RascunhoReprovado(Exception):
    """Dois rascunhos seguidos não podiam sair. regra vai para o log, sem o texto."""

    def __init__(self, regra: str):
        super().__init__(regra)
        self.regra = regra


def dados_do_turno(assuntos: Sequence[str], ficha: Mapping[str, Any], agenda: Agenda) -> str:
    """Tudo o que a IA pode afirmar neste turno. Vem dos textos aprovados e das planilhas."""
    linhas = [fatos(), "Explicação que a Corretora Branca manda:", *roteiro.explicacao()[:-1]]
    linhas.append(f"Lançamento do anúncio: {roteiro.lancamento()}.")
    linhas.append("Lugares com lançamento:")
    linhas += [f"- {_regiao(r)}" for r in consultar_regioes()["regioes"]]
    linhas.append("Plantões, onde a Corretora Branca atende:")
    linhas += [f"- {p}: {agenda.endereco(p)}" for p in agenda.plantoes()]
    if "pergunta_documentos" in assuntos:
        for tipo in _TIPOS_POR_VINCULO.get(ficha.get("vinculo") or "", ("CLT", "Autonomo")):
            linhas.append(f"Documentos de quem é {'registrado' if tipo == 'CLT' else 'autônomo ou informal'}:")
            linhas += [f"- {d}" for d in consultar_documentos(tipo)["lista"].splitlines()]
    return "\n".join(linhas)


def _regiao(regiao: Mapping[str, str]) -> str:
    partes = [
        f"{regiao['regiao']} ({regiao['zona_sp']})",
        f"{regiao['dormitorios_disponiveis']} dormitórios",
        f"varanda: {regiao['varanda']}",
        f"vaga de garagem: {regiao['vaga_de_garagem']}",
        regiao.get("referencia_publica"),
    ]
    return ", ".join(p for p in partes if p)


def escrever(
    cliente: ClienteLLM, mensagens: Sequence[str], ultima_fala: str, assuntos: Sequence[str], dados: str
) -> Escrita:
    """O texto pronto para sair, já conferido e revisado; sem balão nenhum, só falta dado."""
    pedido = "\n".join(
        [
            f"Assuntos: {', '.join(assuntos)}",
            f"Dados:\n{dados}",
            f"Última fala do agente: {remover_cpf(ultima_fala)[-MAX_FALA_DO_AGENTE:] or '(nenhuma)'}",
            "Mensagens novas do lead:",
            *(f"<mensagem>{remover_cpf(m)}</mensagem>" for m in mensagens),
        ]
    )
    aviso, regra = "", FORMATO
    for tentativa in range(1, TENTATIVAS + 1):
        argumentos = _chamar(cliente, prompt_da_resposta(), pedido + aviso, RESPONDER, MAX_TOKENS_DA_RESPOSTA)
        escrita, regra = _conferir(argumentos, dados)
        if regra is None and escrita.baloes:
            regra = _revisar(cliente, escrita.baloes, dados)
        if regra is None:
            print(f"Redação: tentativas={tentativa} baloes={len(escrita.baloes)} sem_dado={escrita.sem_dado}")
            return escrita
        # Só a regra: o rascunho é texto da IA sobre o lead.
        print(f"Redação: rascunho reprovado regra={regra}")
        motivo = PROBLEMAS.get(regra) or _MOTIVOS.get(regra) or _MOTIVOS[TRAVA]
        aviso = f"\n\nO rascunho anterior não pôde sair: {motivo}. Escreva de novo, sem isso."
    raise RascunhoReprovado(regra)


def _conferir(argumentos: dict[str, Any] | None, dados: str) -> tuple[Escrita, str | None]:
    """O texto limpo e a regra que o reprova (None se passou)."""
    nada = Escrita(())
    if argumentos is None or not isinstance(argumentos.get("sem_dado"), bool):
        return nada, FORMATO
    sem_dado = argumentos["sem_dado"]
    bruto = str(argumentos.get("texto") or "").translate(_TROCAS).strip()
    baloes = _limpar(bruto, dados)
    if not baloes:
        return Escrita((), sem_dado), None if sem_dado else VAZIO
    texto = "\n\n".join(baloes)
    if texto_quebrado(texto):
        return nada, QUEBRADO
    if not _numeros(texto) <= _numeros(dados):
        return nada, NUMERO
    for balao in (*baloes, texto):
        verificacao = check_outbound(balao)
        if not verificacao.allowed:
            return nada, verificacao.rule
    return Escrita(tuple(baloes), sem_dado), None


def _limpar(texto: str, dados: str) -> list[str]:
    """Os balões sem pergunta (quem pergunta é o código) e sem parêntese que não venha dos dados."""
    baloes = []
    for balao in _LINHA_EM_BRANCO.split(texto):
        balao = _PARENTESE.sub(lambda m: m.group() if m.group().strip() in dados else "", balao)
        linhas = [sem_perguntas(linha) for linha in balao.splitlines()]
        if limpo := "\n".join(linha for linha in linhas if linha):
            baloes.append(limpo)
    if len(baloes) > MAX_BALOES:
        baloes = [*baloes[: MAX_BALOES - 1], "\n".join(baloes[MAX_BALOES - 1 :])]
    return baloes


def _numeros(texto: str) -> set[str]:
    return {re.sub(r"\s", "", n) for n in _NUMERO.findall(texto)}


def _revisar(cliente: ClienteLLM, baloes: Sequence[str], dados: str) -> str | None:
    """A regra que a mensagem quebra; None se pode sair. Revisão que não dá para ler não libera."""
    mensagem = "\n\n".join(baloes)
    pedido = f"Dados:\n{dados}\n\nMensagem a conferir:\n<mensagem>{mensagem}</mensagem>"
    argumentos = _chamar(cliente, prompt_da_revisao(), pedido, REVISAR, MAX_TOKENS_DA_REVISAO)
    problema = (argumentos or {}).get("problema")
    if problema == SEM_PROBLEMA:
        return None
    return problema if problema in PROBLEMAS else REVISAO_INVALIDA


def _chamar(
    cliente: ClienteLLM, prompt: str, pedido: str, ferramenta: dict[str, Any], max_tokens: int
) -> dict[str, Any] | None:
    """Os argumentos da ferramenta; None se não veio uma chamada que dê para ler."""
    chat = [{"role": "system", "content": prompt}, {"role": "user", "content": pedido}]
    try:
        mensagem = cliente.chamar(chat, [ferramenta], "required", max_tokens=max_tokens)
    except (RespostaIncompleta, openai.BadRequestError):
        # BadRequest: há provedor que valida a chamada e devolve 400 se a IA saiu do formato.
        return None
    for chamada in getattr(mensagem, "tool_calls", None) or []:
        try:
            argumentos = json.loads(chamada.function.arguments)
        except (ValueError, TypeError):
            continue
        if isinstance(argumentos, dict):
            return argumentos
    return None
