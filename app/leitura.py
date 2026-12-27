"""O que o lead quis dizer: uma chamada curta à IA, com saída em campos fechados.

A IA lê (app/prompts/leitura.md define cada sinal pelo significado) e o código
confere: o trecho que prova o sinal existe na mensagem, e o valor é permitido
agora (um horário só se foi oferecido). O que não confere ganha uma segunda
leitura e, depois dela, é descartado. Quem decide o que fazer com os sinais é
o código, fora daqui (app/regras.py).

Falha do provedor (LimiteDoProvedor, openai.APIError) sobe para quem chama.
"""

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

import openai

from app import andamento as etapas
from app import regras
from app.andamento import Andamento
from app.llm import ClienteLLM, RespostaIncompleta, esforco_da_leitura
from app.privacidade import remover_cpf
from app.prompts import prompt_da_leitura

NAO_ENTENDIDO = "nao_entendido"
RECUSOU = "recusou"
DE_QUEM = ("lead", "compra_junto", "outra_pessoa", "incerto")
MODOS = ("afirma", "nega", "pergunta", "passado", "depois", "incerto")
PERIODOS = ("manha", "tarde", "noite")
DIAS = ("hoje", "amanha", "segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")

# Sinal -> valores aceitos. None: o sinal não leva valor. LIVRE: texto curto
# do lead. OFERTA: depende do que foi oferecido (_erro_do_valor).
LIVRE, NUMERO, DATA, OFERTA = ("livre",), ("numero",), ("data",), ("oferta",)
SINAIS: dict[str, tuple[str, ...] | None] = {
    **dict.fromkeys(regras.PASSAGENS),
    "pede_visita": None,
    "escolhe_analise": None,
    "aceita": None,
    "periodo": PERIODOS,
    "dia": DATA,
    "horario": OFERTA,
    "plantao": OFERTA,
    "tanto_faz": None,
    "preferencia": LIVRE,
    "mudou_de_ideia": ("caminho", "periodo", "dia", "horario", "plantao"),
    "composicao": ("individual", "composta"),
    "vinculo": ("clt", "autonomo", "informal"),
    "renda": NUMERO,
    "regiao_atual": LIVRE,
    "regiao_interesse": LIVRE,
    "contato_anterior": ("primeiro_contato", "ja_visitou", "ja_fez_analise", "ja_conversou"),
    "motivo_contato": LIVRE,
    "pergunta_valor": None,
    "pergunta_endereco": None,
    "pergunta_regiao": LIVRE,
    "pergunta_documentos": None,
    "medo_de_golpe": None,
    "pergunta_robo": None,
    "outro_assunto": None,
    "adia": None,
    "desiste": None,
    "pede_para_parar": None,
    NAO_ENTENDIDO: None,
}
# Escolha da visita: só vale sem dúvida.
ESCOLHAS = frozenset({"horario", "plantao", "tanto_faz"})
VALOR_OPCIONAL = frozenset({"pergunta_regiao"})

MAX_VALOR_LIVRE = 120
MAX_RENDA = 100_000
# O raciocínio do modelo conta aqui: com os 500 da resposta, uma mensagem com
# vários sinais sairia cortada.
MAX_TOKENS_DA_LEITURA = 2000
MAX_FALA_DO_AGENTE = 900
TENTATIVAS = 2

# Formatos exatos do que a IA devolve, e não leitura do texto do lead.
_DIA_E_MES = re.compile(r"\d{1,2}/\d{1,2}")
_MILHAR = re.compile(r"\.(?=\d{3}\b)")
_ALGARISMOS_DEMAIS = re.compile(r"\d{5}")

FERRAMENTA = {
    "type": "function",
    "function": {
        "name": "registrar_sinais",
        "description": "Anota os sinais das mensagens novas do lead.",
        "parameters": {
            "type": "object",
            "properties": {
                "sinais": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "properties": {
                            "trecho": {"type": "string"},
                            "sinal": {"type": "string", "enum": list(SINAIS)},
                            "de_quem": {"type": "string", "enum": list(DE_QUEM)},
                            "modo": {"type": "string", "enum": list(MODOS)},
                            "valor": {"type": "string"},
                        },
                        "required": ["trecho", "sinal", "de_quem", "modo", "valor"],
                    },
                }
            },
            "required": ["sinais"],
        },
    },
}

_O_QUE_A_ETAPA_ESPERA = {
    etapas.INICIO: "primeira mensagem do lead",
    etapas.ABERTURA: "se pode conversar por aqui",
    etapas.CONTATO: "se ele já visitou, fez análise ou é o primeiro contato",
    etapas.RENDA: "se compra sozinho ou junta renda com alguém",
    etapas.VINCULO: "se trabalha registrado ou é autônomo",
    etapas.CAMINHO: "se prefere a análise on-line ou a visita",
    etapas.DOCUMENTOS: "os documentos para a análise",
    etapas.V_PERIODO: "o período da visita",
    etapas.V_HORARIO: "um dos horários oferecidos",
    etapas.V_PLANTAO: "um dos plantões oferecidos",
    etapas.V_PREFERENCIA: "que dia, horário ou região ele prefere",
    etapas.ENCERRADA: "nada: o agente já se despediu",
}


@dataclass(frozen=True)
class Sinal:
    nome: str
    valor: str = ""
    de_quem: str = "lead"
    modo: str = "afirma"
    # Só em memória, para a conferência: nunca vai para o log.
    trecho: str = ""


@dataclass(frozen=True)
class Leitura:
    sinais: tuple[Sinal, ...]
    chamadas: int = 1
    descartados: int = 0


class LeituraInvalida(Exception):
    """As duas leituras vieram sem uma chamada utilizável da ferramenta."""


def ler(
    cliente: ClienteLLM,
    mensagens: Sequence[str],
    ultima_fala: str,
    andamento: Andamento,
    plantoes: Sequence[str],
    momento: datetime,
) -> Leitura:
    """Os sinais das mensagens novas, já conferidos. plantoes: os da agenda, na ordem dela."""
    mensagens = [remover_cpf(m) for m in mensagens]
    chat = [
        {"role": "system", "content": prompt_da_leitura()},
        {"role": "user", "content": _contexto(mensagens, ultima_fala, andamento, plantoes, momento)},
    ]
    validos: list[Sinal] = []
    # Sinais de passar que não conferiram na primeira leitura: repetidos na
    # segunda, valem (na dúvida, a corretora olha).
    duvidosos: set[tuple[str, str]] = set()
    descartados = 0
    veio_alguma = False
    aviso = ""
    for tentativa in range(1, TENTATIVAS + 1):
        pedido = [*chat[:-1], {**chat[-1], "content": chat[-1]["content"] + aviso}]
        brutos = _chamar(cliente, pedido)
        if brutos is None:
            aviso = "\n\nA leitura anterior veio sem uma chamada válida de registrar_sinais. Leia de novo."
            continue
        veio_alguma = True
        erros = []
        da_vez = []
        recusados = []
        for bruto in brutos:
            sinal, erro = conferir(bruto, mensagens, andamento, plantoes)
            if erro is None:
                da_vez.append(sinal)
            else:
                erros.append(erro)
                recusados.append(sinal)
        repetidos = [s for s in recusados if s and _passa(s) and (s.nome, s.modo) in duvidosos]
        # O sinal de passar que já tinha conferido continua valendo.
        validos = [s for s in validos if _passa(s)] + da_vez + repetidos
        descartados = len(recusados) - len(repetidos)
        if not erros:
            break
        duvidosos = {(s.nome, s.modo) for s in recusados if s}
        aviso = "\n\nNa leitura anterior, estes sinais foram recusados:\n- " + "\n- ".join(erros) + "\nLeia de novo."
    if not veio_alguma:
        raise LeituraInvalida
    sinais = _sem_conflito(validos, andamento)
    # Só o que é seguro no log: quantos sinais, nunca o texto.
    print(f"Leitura: sinais={len(sinais)} chamadas={tentativa} descartados={descartados}")
    return Leitura(sinais, tentativa, descartados)


def _chamar(cliente: ClienteLLM, chat: list[dict[str, str]]) -> list[Any] | None:
    """Os sinais como a IA mandou; None se não veio uma chamada que dê para ler."""
    try:
        mensagem = cliente.chamar(
            chat,
            [FERRAMENTA],
            "required",
            max_tokens=MAX_TOKENS_DA_LEITURA,
            temperatura=0,
            esforco=esforco_da_leitura(),
        )
    except RespostaIncompleta:
        return None
    except openai.BadRequestError:
        # Há provedor que valida a chamada da ferramenta e devolve 400 se a IA
        # saiu do formato. Configuração errada também dá 400: nas duas vezes,
        # vira LeituraInvalida.
        return None
    for chamada in getattr(mensagem, "tool_calls", None) or []:
        try:
            sinais = json.loads(chamada.function.arguments)["sinais"]
        except (ValueError, KeyError, TypeError):
            continue
        if isinstance(sinais, list) and sinais:
            return sinais
    return None


def _contexto(
    mensagens: Sequence[str], ultima_fala: str, andamento: Andamento, plantoes: Sequence[str], momento: datetime
) -> str:
    linhas = [
        f"Hoje: {DIAS[2 + momento.weekday()]}, {momento:%d/%m/%Y}",
        f"O agente espera: {_O_QUE_A_ETAPA_ESPERA[andamento.etapa]}",
    ]
    if andamento.dia:
        linhas.append(f"Dia oferecido: {DIAS[2 + andamento.dia.weekday()]}, {andamento.dia:%d/%m}")
    if andamento.horarios_oferecidos:
        linhas.append(f"Horários oferecidos, em ordem: {', '.join(andamento.horarios_oferecidos)}")
    if andamento.plantoes_oferecidos:
        linhas.append(f"Plantões oferecidos, em ordem: {', '.join(andamento.plantoes_oferecidos)}")
    linhas.append(f"Todos os plantões: {', '.join(plantoes)}")
    linhas.append(f"Última fala do agente: {remover_cpf(ultima_fala)[-MAX_FALA_DO_AGENTE:] or '(nenhuma)'}")
    linhas.append("Mensagens novas do lead:")
    linhas += [f"<mensagem>{m}</mensagem>" for m in mensagens]
    return "\n".join(linhas)


def conferir(
    bruto: Any, mensagens: Sequence[str], andamento: Andamento, plantoes: Sequence[str]
) -> tuple[Sinal | None, str | None]:
    """O sinal e o erro que o recusa (None se confere). O erro volta para a IA na segunda leitura."""
    if not isinstance(bruto, dict) or bruto.get("sinal") not in SINAIS:
        return None, "sinal fora da lista"
    nome = bruto["sinal"]
    de_quem, modo = bruto.get("de_quem"), bruto.get("modo")
    if de_quem not in DE_QUEM or modo not in MODOS:
        return None, f"{nome}: de_quem ou modo fora da lista"
    valor, trecho = str(bruto.get("valor") or "").strip(), str(bruto.get("trecho") or "")
    if SINAIS[nome] is None:
        valor = ""  # valor a mais não muda o sinal
    sinal = Sinal(nome, valor, de_quem, modo, trecho)
    if nome != NAO_ENTENDIDO and not _trecho_existe(trecho, mensagens):
        return sinal, f"{nome}: o trecho não está nas mensagens, copie letra por letra"
    valor, erro = _valor_conferido(nome, valor, andamento, plantoes)
    if erro:
        return sinal, f"{nome}: {erro}"
    return Sinal(nome, valor, de_quem, modo, trecho), None


def _valor_conferido(
    nome: str, valor: str, andamento: Andamento, plantoes: Sequence[str]
) -> tuple[str, str | None]:
    aceitos = SINAIS[nome]
    if aceitos is None:
        return "", None
    if not valor:
        return "", None if nome in VALOR_OPCIONAL else "falta o valor"
    if aceitos is OFERTA:
        oferecidos = andamento.horarios_oferecidos if nome == "horario" else andamento.plantoes_oferecidos
        # Plantão que existe pode ser pedido pelo nome; horário, só o oferecido.
        aceitos = (*(oferecidos if nome == "horario" else plantoes), *((RECUSOU,) if oferecidos else ()))
    elif aceitos is LIVRE:
        limpo = " ".join(remover_cpf(valor).split())[:MAX_VALOR_LIVRE]
        return limpo, "valor com número longo" if _ALGARISMOS_DEMAIS.search(limpo) else None
    elif aceitos is NUMERO:
        try:
            numero = float(_MILHAR.sub("", valor).replace(",", "."))
        except ValueError:
            return valor, "valor deve ser só o número, em reais"
        return f"{numero:.2f}", None if 1 <= numero <= MAX_RENDA else "renda fora do limite"
    elif aceitos is DATA:
        if _DIA_E_MES.fullmatch(valor):
            return valor, None if _data_existe(valor) else "essa data não existe"
        aceitos = DIAS
    achado = next((a for a in aceitos if _dobrar(a) == _dobrar(valor)), None)
    if achado is None:
        return valor, f"valor deve ser um de: {', '.join(aceitos) or 'nenhum (nada foi oferecido)'}"
    return achado, None


def _data_existe(dia_e_mes: str) -> bool:
    dia, mes = map(int, dia_e_mes.split("/"))
    try:
        date(2028, mes, dia)  # ano bissexto: 29/02 existe
    except ValueError:
        return False
    return True


def _trecho_existe(trecho: str, mensagens: Sequence[str]) -> bool:
    """O trecho está nas mensagens, sem contar acento, maiúscula, pontuação e espaço a mais."""
    tudo = " ".join(mensagens)
    dobrado = _dobrar(trecho)
    if not dobrado:  # só emoji ou pontuação: compara como veio
        return bool(trecho.strip()) and trecho.strip() in tudo
    return dobrado in _dobrar(tudo)


def _dobrar(texto: str) -> str:
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return " ".join("".join(c if c.isalnum() else " " for c in sem_acento).split())


def _passa(sinal: Sinal) -> bool:
    return regras.motivo_da_passagem(sinal.nome, sinal.modo, sinal.de_quem) is not None


def _sem_conflito(sinais: Sequence[Sinal], andamento: Andamento) -> tuple[Sinal, ...]:
    """Sem repetição e só com escolha clara: na dúvida, o agente pergunta de novo.

    Dois horários (ou plantões) escolhidos, ou uma escolha incerta, não é
    escolha. Recusar um por um todos os oferecidos é o mesmo que "recusou".
    """
    unicos: dict[tuple[str, str, str, str], Sinal] = {}
    for sinal in sinais:
        unicos.setdefault((sinal.nome, sinal.valor, sinal.de_quem, sinal.modo), sinal)
    restantes = [s for s in unicos.values() if s.nome not in ESCOLHAS or s.modo not in ("incerto", "depois")]
    for nome in ("horario", "plantao"):
        escolhas = [s for s in restantes if s.nome == nome and s.modo != "nega"]
        if len({s.valor for s in escolhas}) > 1:
            restantes = [s for s in restantes if s not in escolhas]
        oferecidos = andamento.horarios_oferecidos if nome == "horario" else andamento.plantoes_oferecidos
        negados = [s for s in restantes if s.nome == nome and s.modo == "nega"]
        if oferecidos and set(oferecidos) <= {s.valor for s in negados}:
            restantes = [s for s in restantes if s not in negados]
            restantes.append(Sinal(nome, RECUSOU, negados[0].de_quem, "afirma", negados[0].trecho))
    # Pediu outra hora em vez de escolher: os horários oferecidos não servem.
    # Com o plantão na mesma mensagem, a preferência é de lugar.
    preferencia = next((s for s in restantes if s.nome == "preferencia" and s.modo != "nega"), None)
    if andamento.etapa == etapas.V_HORARIO and preferencia and not {"horario", "plantao"} & {s.nome for s in restantes}:
        restantes.append(Sinal("horario", RECUSOU, preferencia.de_quem, "afirma", preferencia.trecho))
    com_sentido = [s for s in restantes if s.nome != NAO_ENTENDIDO]
    return tuple(com_sentido) or (Sinal(NAO_ENTENDIDO, de_quem="incerto", modo="incerto"),)
