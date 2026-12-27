"""Prova da leitura (app/leitura.py) com a IA de verdade, num arquivo de frases marcadas.

Uso:
    python scripts/provar_leitura.py ARQUIVO [--limite N] [--pausa SEGUNDOS] [--detalhe]

Lê LLM_BASE_URL, LLM_API_KEY e LLM_MODEL do ambiente ou do .env. Não toca no
banco nem no WhatsApp. O formato do arquivo está em evals/leitura.txt.

Cada frase pronta é anotada em ARQUIVO.progresso.jsonl: rodar de novo continua
de onde parou. Linha editada, leitura.md mudado ou outro modelo: roda de novo.

Nem a tela nem o progresso levam as frases: só o número da linha, os sinais e
as contas. --detalhe mostra o que foi lido nas linhas com erro, sem os valores
escritos pelo lead. Saída 0 se tudo rodou e as metas foram batidas.
"""

import argparse
import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

# Rodando como "python scripts/provar_leitura.py", a raiz do repo não está no path.
RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ))

import openai  # noqa: E402

from app import andamento as e  # noqa: E402
from app import leitura, llm, metricas, regras, roteiro  # noqa: E402
from app.agent import FECHAMENTO_DA_LISTA, PERGUNTA_DO_PERIODO  # noqa: E402
from app.andamento import Andamento  # noqa: E402
from app.dados import HORARIOS_POR_PERIODO, Agenda  # noqa: E402
from app.decisao import Decisao, decidir  # noqa: E402
from app.fonte_dados import carregar_csvs, separar_locais  # noqa: E402
from app.guardrails import SAO_PAULO  # noqa: E402
from app.leitura import SINAIS, Sinal  # noqa: E402
from app.prompts import prompt_da_leitura  # noqa: E402

# Sobre a ação do agente (app/decisao.py), não sobre cada sinal.
META_PASSAR, META_ETAPA = 0.95, 0.90
# Sem valor na marcação, não daria para saber se a leitura acertou.
VALOR_OBRIGATORIO = {"horario", "plantao", "periodo", "dia", "composicao", "vinculo", "contato_anterior", "renda"}
DE_CADA_PESSOA = {"vinculo", "renda"}
# Data fixa: o mesmo arquivo dá o mesmo pedido em qualquer dia.
MOMENTO = datetime(2027, 1, 5, 10, 0, tzinfo=SAO_PAULO)
DIA_OFERECIDO = date(2027, 1, 6)


@dataclass(frozen=True)
class Esperado:
    """tipo: "tem" (veio e vale), "nega" (veio negado), "nao" (não pode valer) ou "vai" (etapa seguinte)."""

    tipo: str
    sinal: str
    valor: str = ""
    de_quem: str = ""


@dataclass(frozen=True)
class Frase:
    linha: int
    chave: str
    etapa: str
    esperados: tuple[Esperado, ...]
    mensagens: tuple[str, ...]


@dataclass
class Conta:
    acertos: int = 0
    faltou: list[int] = field(default_factory=list)
    sobrou: list[int] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.acertos + len(self.faltou) + len(self.sobrou)


@dataclass(frozen=True)
class Acao:
    passou_certo: bool
    devia_passar: bool
    # None quando não se aplica: devia passar, ou passou sem dever.
    etapa_certa: bool | None
    motivo_trocado: bool
    escolha_indevida: bool


def plantoes() -> list[str]:
    return separar_locais(carregar_csvs()["agenda_plantao.csv"][0]["local_plantao"])


def contexto(etapa: str) -> tuple[str, Andamento]:
    """A última fala do agente e o andamento de cada etapa; "etapa:variante" troca a oferta."""
    nome, _, variante = etapa.partition(":")
    locais = plantoes()
    if nome == e.V_HORARIO:
        periodo = variante or "manha"
        if periodo not in HORARIOS_POR_PERIODO:
            raise ValueError(f"etapa desconhecida: {etapa}")
        a, b = HORARIOS_POR_PERIODO[periodo]
        fala = f"Tenho quarta-feira, 06/01, às {a} ou às {b}. Qual horário fica melhor pra você?"
        return fala, Andamento(
            nome, quer="visita", periodo=periodo, dia=DIA_OFERECIDO, horarios_oferecidos=(a, b)
        )
    base = Andamento(e.V_PLANTAO, quer="visita", periodo="manha", dia=DIA_OFERECIDO, horario="9h")
    dois, outros = tuple(locais[:2]), tuple(locais[2:])
    fixas = {
        "inicio": ("", Andamento()),
        "contato": (
            "Você já visitou ou fez análise de crédito, ou é o seu primeiro contato?",
            Andamento(e.CONTATO),
        ),
        "contato:abertura": ("Podemos conversar por aqui?", Andamento(e.ABERTURA)),
        "renda": (roteiro.explicacao()[-1], Andamento(e.RENDA, explicacao_enviada=True)),
        "vinculo": ("Você trabalha registrado ou é autônomo?", Andamento(e.VINCULO, explicacao_enviada=True)),
        "caminho": (
            "A gente pode fazer a sua análise on-line, com retorno da Caixa em até 24h, ou você visita o "
            "plantão primeiro. Qual fica melhor pra você?",
            Andamento(e.CAMINHO, explicacao_enviada=True),
        ),
        "documentos": (FECHAMENTO_DA_LISTA, Andamento(e.DOCUMENTOS, explicacao_enviada=True, quer="analise")),
        "v_periodo": (PERGUNTA_DO_PERIODO, Andamento(e.V_PERIODO, quer="visita")),
        "v_plantao": (
            f"Tenho o plantão {dois[0]} e o {dois[1]}. Qual fica melhor pra você?",
            replace(base, plantoes_oferecidos=dois),
        ),
        "v_plantao:outros": (
            f"Sem problema! Tenho também o {' e o '.join(outros)}. Algum fica melhor pra você?",
            replace(base, plantoes_oferecidos=outros, plantoes_recusados=dois),
        ),
        "v_preferencia": (
            "Sem problema! Qual dia e horário ficam melhor pra você?",
            Andamento(e.V_PREFERENCIA, quer="visita"),
        ),
    }
    if etapa not in fixas:
        raise ValueError(f"etapa desconhecida: {etapa}")
    return fixas[etapa]


def ficha(etapa: str) -> dict:
    """O que o lead já tinha contado quando chegou à etapa."""
    contada = {"contato_anterior": False, "composicao_renda": "individual", "vinculo": "clt"}
    faltam = {
        e.INICIO: contada.keys(),
        e.CONTATO: contada.keys(),
        e.RENDA: ("composicao_renda", "vinculo"),
        e.VINCULO: ("vinculo",),
    }.get(etapa.partition(":")[0], ())
    return {campo: valor for campo, valor in contada.items() if campo not in faltam}


def ler_arquivo(texto: str) -> list[Frase]:
    """As frases do arquivo. Erro de formato diz a linha, nunca a frase."""
    frases = []
    for numero, linha in enumerate(texto.splitlines(), start=1):
        if not linha.strip() or linha.lstrip().startswith("#"):
            continue
        partes = [p.strip() for p in linha.split("|", 2)]
        if len(partes) != 3 or not all(partes):
            raise ValueError(f"linha {numero}: use  etapa | esperado | mensagem")
        etapa, marcas, mensagem = partes
        try:
            _, andamento = contexto(etapa)
            esperados = tuple(_esperado(marca.strip(), andamento) for marca in marcas.split(","))
        except ValueError as erro:
            raise ValueError(f"linha {numero}: {erro}") from None
        chave = hashlib.sha256(" | ".join(partes).encode()).hexdigest()
        frases.append(Frase(numero, chave, etapa, esperados, tuple(m.strip() for m in mensagem.split("//"))))
    return frases


def _esperado(marca: str, andamento: Andamento) -> Esperado:
    tipo, dois_pontos, resto = marca.partition(":")
    if not dois_pontos:
        tipo, resto = "tem", marca
    if tipo == "vai":
        if resto not in e.ETAPAS:
            raise ValueError(f"etapa desconhecida em {marca}")
        return Esperado(tipo, resto)
    alvo, _, valor = resto.partition("=")
    sinal, _, de_quem = alvo.partition("@")
    if tipo not in ("tem", "nega", "nao") or sinal not in SINAIS:
        raise ValueError(f"marcação desconhecida: {marca}")
    if de_quem and de_quem not in leitura.DE_QUEM:
        raise ValueError(f"pessoa desconhecida: {de_quem}")
    if valor:
        valor, erro = leitura._valor_conferido(sinal, valor, andamento, plantoes())
        if erro or SINAIS[sinal] is None:
            raise ValueError(f"valor não aceito em {sinal} nesta etapa")
    elif tipo == "tem" and sinal in VALOR_OBRIGATORIO:
        raise ValueError(f"{sinal} precisa de valor: {sinal}=...")
    return Esperado(tipo, sinal, valor, de_quem)


def vale(sinal: Sinal) -> bool:
    """O sinal faz o agente agir: nos de passar, se passa; nos outros, se não veio negado."""
    if sinal.nome in regras.PASSAGENS:
        return regras.motivo_da_passagem(sinal.nome, sinal.modo, sinal.de_quem) is not None
    return sinal.modo != "nega"


def agir(etapa: str, sinais: Sequence[Sinal]) -> Decisao:
    _, andamento = contexto(etapa)
    return decidir(sinais, andamento, ficha(etapa), Agenda(carregar_csvs(), MOMENTO.date()))


def acao(etapa: str, esperados: Sequence[Esperado], lidos: Sequence[Sinal]) -> Acao:
    """Compara o que o agente faria com os sinais lidos e com os marcados."""
    marcados = [
        Sinal(x.sinal, x.valor or "x", x.de_quem or "lead", "nega" if x.tipo == "nega" else "afirma")
        for x in esperados
        if x.tipo in ("tem", "nega")
    ]
    # O progresso não guarda texto livre do lead: vazio aqui é "disse", e não "não disse".
    ditos = [replace(s, valor=s.valor or "x") if SINAIS[s.nome] is leitura.LIVRE else s for s in lidos]
    certa, feita = agir(etapa, marcados), agir(etapa, ditos)
    vai = next((x.sinal for x in esperados if x.tipo == "vai"), None)
    # "vai:" diz a etapa seguinte quando as marcas não contam tudo: aí não é para passar.
    devia = certa.motivo is not None and vai is None
    passou = feita.motivo is not None
    escolhas = [
        (getattr(feita.andamento, campo), getattr(certa.andamento, campo)) for campo in ("horario", "plantao")
    ]
    # Na passagem, a escolha está no detalhe.
    if feita.detalhe and "local" in feita.detalhe:
        escolhas.append((dict(feita.detalhe), dict(certa.detalhe or {})))
    return Acao(
        passou_certo=bool(lidos) and passou == devia,
        devia_passar=devia,
        etapa_certa=None if devia or passou else bool(lidos) and feita.andamento.etapa == (vai or certa.andamento.etapa),
        motivo_trocado=passou and devia and feita.motivo != certa.motivo,
        escolha_indevida=any(lida is not None and lida != marcada for lida, marcada in escolhas),
    )


def corrigir(esperados: Sequence[Esperado], lidos: Sequence[Sinal]) -> list[list[str]]:
    """[sinal, "ok" | "faltou" | "sobrou"] de cada marca."""
    notas = []
    for esperado in (x for x in esperados if x.tipo != "vai"):
        achou = any(_bate(esperado, sinal) for sinal in lidos)
        if esperado.tipo == "nao":
            notas.append([esperado.sinal, "sobrou" if achou else "ok"])
        else:
            notas.append([esperado.sinal, "ok" if achou else "faltou"])
    marcados = {x.sinal for x in esperados}
    # Passar sem ninguém ter marcado é erro daquele sinal, mesmo sem "nao:".
    for nome in dict.fromkeys(s.nome for s in lidos if s.nome in regras.PASSAGENS and vale(s)):
        if nome not in marcados:
            notas.append([nome, "sobrou"])
    return notas


def _bate(esperado: Esperado, sinal: Sinal) -> bool:
    if sinal.nome != esperado.sinal:
        return False
    if esperado.tipo == "nega":
        if sinal.modo != "nega":
            return False
    elif not vale(sinal):
        return False
    if esperado.de_quem and sinal.de_quem != esperado.de_quem:
        return False
    if not esperado.de_quem and esperado.sinal in DE_CADA_PESSOA and sinal.de_quem not in ("lead", "incerto"):
        return False
    if not esperado.valor:
        return True
    if SINAIS[sinal.nome] is leitura.LIVRE:
        a, b = leitura._dobrar(esperado.valor), leitura._dobrar(sinal.valor)
        return bool(b) and (a in b or b in a)
    return sinal.valor == esperado.valor


def versao(modelo: str, esforco: str = "") -> str:
    """Muda se o prompt, os sinais, a conferência, as regras de passar ou o modelo mudarem: o resultado antigo não vale mais."""
    regras_de_passar = repr([(k, r.motivo, sorted(r.modos), sorted(r.pessoas)) for k, r in regras.PASSAGENS.items()])
    conferencia = Path(leitura.__file__).read_text(encoding="utf-8")
    tudo = prompt_da_leitura() + conferencia + json.dumps(leitura.FERRAMENTA) + regras_de_passar + modelo + esforco
    return hashlib.sha256(tudo.encode()).hexdigest()[:12]


def ler_progresso(caminho: Path, versao_atual: str) -> dict[str, dict]:
    if not caminho.exists():
        return {}
    prontas = {}
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        try:
            anotado = json.loads(linha)
        except ValueError:
            continue  # linha cortada por uma interrupção
        if anotado.get("versao") == versao_atual:
            prontas[anotado["chave"]] = anotado
    return prontas


def resumo(sinal: Sinal) -> str:
    """O sinal sem nada que o lead escreveu: valor livre fica de fora."""
    valor = f"={sinal.valor}" if sinal.valor and SINAIS[sinal.nome] is not leitura.LIVRE else ""
    return f"{sinal.nome}{valor} ({sinal.modo}, {sinal.de_quem})"


def provar(frase: Frase, cliente: llm.ClienteLLM) -> dict:
    fala, andamento = contexto(frase.etapa)
    consumo = metricas.Consumo()
    with metricas.medir(consumo):
        try:
            lidos = leitura.ler(cliente, frase.mensagens, fala, andamento, plantoes(), MOMENTO).sinais
        except leitura.LeituraInvalida:
            lidos = ()
    return {
        "chave": frase.chave,
        "notas": corrigir(frase.esperados, lidos),
        "lidos": [[s.nome, "" if SINAIS[s.nome] is leitura.LIVRE else s.valor, s.de_quem, s.modo] for s in lidos],
        "chamadas": consumo.chamadas,
        "entrada": consumo.tokens_entrada,
        "saida": consumo.tokens_saida,
    }


def relatorio(frases: Sequence[Frase], prontas: Mapping[str, dict], detalhe: bool = False) -> tuple[str, bool]:
    feitas = [(f, prontas[f.chave]) for f in frases if f.chave in prontas]
    acoes = [(f, acao(f.etapa, f.esperados, [Sinal(*s) for s in p["lidos"]])) for f, p in feitas]
    linhas = lambda erradas: f"  linha(s) {', '.join(str(f.linha) for f, _ in erradas)}" if erradas else ""  # noqa: E731

    saida = [f"Frases: {len(feitas)} de {len(frases)}", "", "AÇÃO (é o que vale para as metas)"]
    metas = True
    for titulo, meta, casos, certo in (
        ("Decisão de passar", META_PASSAR, acoes, lambda a: a.passou_certo),
        ("  passou quando devia", None, [x for x in acoes if x[1].devia_passar], lambda a: a.passou_certo),
        ("  não passou quando não devia", None, [x for x in acoes if not x[1].devia_passar], lambda a: a.passou_certo),
        ("Etapa certa", META_ETAPA, [x for x in acoes if x[1].etapa_certa is not None], lambda a: a.etapa_certa),
    ):
        erradas = [x for x in casos if not certo(x[1])]
        taxa = (len(casos) - len(erradas)) / len(casos) if casos else 0.0
        if meta is not None:
            metas &= taxa >= meta
        alvo = f" (meta {meta:.0%})" if meta is not None else ""
        saida.append(f"{titulo}: {len(casos) - len(erradas)}/{len(casos)} = {taxa:.0%}{alvo}{linhas(erradas)}")
    indevidas = [x for x in acoes if x[1].escolha_indevida]
    trocados = [x for x in acoes if x[1].motivo_trocado]
    saida.append(f"Escolha de visita que o lead não fez: {len(indevidas)} (meta 0){linhas(indevidas)}")
    saida.append(f"Passou, mas com outro motivo: {len(trocados)}{linhas(trocados)}")

    contas: dict[str, Conta] = defaultdict(Conta)
    for frase, pronta in feitas:
        for sinal, nota in pronta["notas"]:
            if nota == "ok":
                contas[sinal].acertos += 1
            else:
                getattr(contas[sinal], nota).append(frase.linha)
    saida += ["", "SINAIS (diagnóstico)"]
    for nome in (n for n in SINAIS if n in contas):
        conta = contas[nome]
        erros = [f"{tipo} na(s) linha(s) {', '.join(map(str, onde))}"
                 for tipo, onde in (("faltou", conta.faltou), ("sobrou", conta.sobrou)) if onde]  # fmt: skip
        saida.append(f"  {nome:<20} {conta.acertos:>3}/{conta.total:<3} {'; '.join(erros)}".rstrip())
    if feitas:
        soma = {c: sum(p[c] for _, p in feitas) for c in ("chamadas", "entrada", "saida")}
        saida += [
            "",
            f"Por frase, em média: {soma['chamadas'] / len(feitas):.2f} chamada(s), "
            f"{soma['entrada'] / len(feitas):.0f} tokens de entrada e {soma['saida'] / len(feitas):.0f} de saída",
        ]
    if detalhe:
        ruins = {f.linha for f, a in acoes if not a.passou_certo or a.etapa_certa is False or a.escolha_indevida}
        saida += ["", "Lido nas linhas com erro:"]
        for frase, pronta in feitas:
            if frase.linha in ruins or any(nota != "ok" for _, nota in pronta["notas"]):
                marca = "ação errada" if frase.linha in ruins else "só o sinal"
                lido = "; ".join(resumo(Sinal(*s)) for s in pronta["lidos"]) or "nada"
                saida.append(f"  linha {frase.linha} ({marca}): {lido}")
    return "\n".join(saida), metas and not indevidas and len(feitas) == len(frases)


def _carregar_env() -> None:
    """LLM_* do .env, sem sobrepor o ambiente. Nenhuma outra variável é lida."""
    arquivo = RAIZ / ".env"
    if not arquivo.exists():
        return
    for linha in arquivo.read_text(encoding="utf-8").splitlines():
        nome, igual, valor = linha.partition("=")
        if igual and nome.strip().startswith("LLM_"):
            os.environ.setdefault(nome.strip(), valor.strip().strip("\"'"))


def main() -> int:
    argumentos = argparse.ArgumentParser(description="Prova da leitura com a IA de verdade.")
    argumentos.add_argument("arquivo", type=Path)
    argumentos.add_argument("--limite", type=int, help="no máximo N frases novas nesta vez")
    argumentos.add_argument("--pausa", type=float, default=0, help="segundos entre as frases")
    argumentos.add_argument("--detalhe", action="store_true", help="mostra os sinais lidos nas linhas com erro")
    opcoes = argumentos.parse_args()

    _carregar_env()
    try:
        frases = ler_arquivo(opcoes.arquivo.read_text(encoding="utf-8"))
        config = llm.ler_configuracao()
    except (OSError, ValueError, RuntimeError) as erro:
        print(f"Não deu para começar: {erro}")
        return 1
    versao_atual = versao(config.model, llm.esforco_da_leitura() or config.reasoning_effort or "")
    progresso = opcoes.arquivo.with_name(opcoes.arquivo.name + ".progresso.jsonl")
    prontas = ler_progresso(progresso, versao_atual)
    faltam = [f for f in frases if f.chave not in prontas][: opcoes.limite]
    cliente = llm.ClienteChat(config)
    with progresso.open("a", encoding="utf-8") as anotar:
        for posicao, frase in enumerate(faltam):
            if posicao:
                time.sleep(opcoes.pausa)
            try:
                pronta = {"versao": versao_atual, **provar(frase, cliente)}
            except (llm.LimiteDoProvedor, openai.APIError) as erro:
                # Sem o corpo do erro: pode trazer a frase.
                print(f"\nParou na linha {frase.linha}: {type(erro).__name__}. Rode de novo para continuar.")
                break
            prontas[frase.chave] = pronta
            anotar.write(json.dumps(pronta) + "\n")
            anotar.flush()
    texto, metas = relatorio(frases, prontas, opcoes.detalhe)
    print("\n" + texto)
    return 0 if metas else 1


if __name__ == "__main__":
    sys.exit(main())
