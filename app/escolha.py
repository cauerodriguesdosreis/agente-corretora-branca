"""O que já ficou decidido da visita, lido da conversa pelo código.

A IA oferecia horário e plantão juntos e passava a visita com um local que o
lead nunca escolheu. Aqui a conversa é relida em ordem: o que o agente
ofereceu (dia, horários, plantões) e o que o lead escolheu ou recusou. As
ferramentas da visita (app/ferramentas.py) entregam só a etapa que falta e só
aceitam o que está aqui. Na dúvida, não é escolha: a IA pergunta de novo.
"""

import re
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta

from app.ficha import oracoes

# Como o lead fala o dia; mesma ordem de date.weekday().
NOMES_DIAS = ("segunda-feira", "terça-feira", "quarta-feira", "quinta-feira", "sexta-feira", "sábado", "domingo")
# Dois horários por período, decididos aqui e não pela IA: ela oferecia
# horário fora da janela ou de dia sem plantão. Os testes conferem que
# cabem nas janelas da agenda_plantao.csv.
HORARIOS_POR_PERIODO = {"manha": ("9h", "11h"), "tarde": ("14h", "16h"), "noite": ("19h", "19h30")}
HORARIOS_OFERECIDOS = tuple(h for horarios in HORARIOS_POR_PERIODO.values() for h in horarios)

HORARIO = "horario"
LOCAL = "local"


@dataclass(frozen=True)
class EscolhaDaVisita:
    """Vazia: nada oferecido nem escolhido."""

    # Dias que o agente ofereceu por último e que ainda não passaram.
    dias: tuple[date, ...] = ()
    horario: str | None = None
    local: str | None = None
    recusados: frozenset[str] = frozenset()
    # Nas mensagens novas: perguntou onde fica, e o plantão que citou sem escolher.
    onde_fica: bool = False
    citado: str | None = None
    # O que está na mesa: últimas opções ditas pelo agente e a pergunta em aberto.
    horarios_oferecidos: tuple[str, ...] = ()
    locais_oferecidos: tuple[str, ...] = ()
    pendente: str | None = None


# --- texto ----------------------------------------------------------------------

_NUMEROS = {
    "duas": "2", "quatro": "4", "sete": "7", "nove": "9", "onze": "11", "quatorze": "14", "catorze": "14",
    "dezesseis": "16", "dezenove": "19",
}  # fmt: skip
_DATA = re.compile(r"\b(\d{1,2})/(\d{1,2})(?:/\d{2,4})?\b")
_H = r"(?:h|hs|hrs|horas?)"
# Todo jeito de escrever a hora vira "19h30" ou "19h00".
_FORMAS_DA_HORA = (
    (re.compile(rf"\b(\d{{1,2}}) ?{_H}(?: e)? ?([0-5]\d)(?: ?min(?:utos)?)?\b"), r"\1h\2"),
    (re.compile(r"\b(\d{1,2})[:.]([0-5]\d)\b"), r"\1h\2"),
    (re.compile(rf"\b(\d{{1,2}})(?: ?{_H})? e (?:meia|30)\b"), r"\1h30"),
    (re.compile(rf"\b(\d{{1,2}}) ?{_H}(?![a-z0-9])"), r"\1h00"),
)
_QUANDO = r"(?: (?:da|de|a) (manha|tarde|noite))?"
_HORA_ESCRITA = re.compile(rf"\b(\d{{1,2}})h(\d\d)\b{_QUANDO}")
_HORA_SOLTA = re.compile(rf"\b(?:as|pras|das|pelas) (\d{{1,2}})\b{_QUANDO}|\b(\d{{1,2}}) (?:da|de) (manha|tarde|noite)\b")
# "Depois das 19h" é um limite, não a escolha das 19h.
_LIMITE = re.compile(r"\b(?:depois|antes|a partir|por volta|ate|apos)(?: d?as?)? \d{1,2}(?:h\d\d)?(?: da (?:manha|tarde|noite))?")
_CUMPRIMENTO = re.compile(r"\b(?:bo[am]|otim[ao]) (?:dia|tarde|noite)\b|\b(?:ante)?ontem (?:a|de) (?:manha|tarde|noite)\b")
_PERIODO = re.compile(r"\b(manha|tarde|noite)\b")
_DIA = re.compile(r"\b(segunda|terca|quarta|quinta|sexta|sabado|domingo)\b(?! (?:opcao|vez|pessoa|parte))")
# "De segunda a sexta" é a semana toda, não um dia oferecido.
_FAIXA_DE_DIAS = re.compile(r"\bde (?:segunda|terca)(?:-feira)? a (?:sexta|sabado)(?:-feira)?\b")
_SEMANA = ("segunda", "terca", "quarta", "quinta", "sexta", "sabado", "domingo")

_NEGACAO = re.compile(r"\b(?:nao|nem|nunca|nenhum|nenhuma|ruim|impossivel|longe|distante|contramao|dificil|complicado)\b")
# A rotina dele, e não quando ou onde quer visitar.
_ROTINA = re.compile(r"\b(?:trabalho|trabalhar|estudo|saio|largo|entro|moro|mora|perto d[eo]|conheco)\b")
_NEUTRO = re.compile(
    r"\b(?:bom dia|boa tarde|boa noite|pode ser|pode|por favor|ta bom|ta otimo|fica melhor|melhor|fico com|vou|prefiro|"
    r"quero|sim|ok|entao|mesmo|perfeito|fechou|fechado|beleza|claro|oi|acho que|pra mim|as|o|a|no|na|de|do|da|em|eh|com)\b"
)
_ORDEM = re.compile(r"(primeir[oa]|segundo|segunda opcao|ultim[oa])(?: (?:opcao|um))?(?: (horario|hora|plantao|local|lugar))?")
_TANTO_FAZ = re.compile(
    r"\b(?:tanto faz|qualquer|indiferente|(?:voce|vc) (?:que )?(?:sabe|escolhe|decide)|(?:os|as) (?:dois|duas) (?:servem|dao))\b"
)
_ACEITA = re.compile(
    r"(?:(?:sim|pode|pode ser|ok|isso|isso mesmo|fechado|fechou|beleza|perfeito|claro|serve|combinado|bora|ta bom|esse|"
    r"esse mesmo|nele|nesse|da sim|certo|por mim|otimo)(?: |$))+"
)
_FALA_DE_HORARIO = re.compile(r"\b(?:horarios?|horas?)\b")
_FALA_DE_LOCAL = re.compile(r"\b(?:plantao|plantoes|local|locais|lugar|lugares|stand|endereco)\b")
_RECUSA = re.compile(
    r"\b(?:longe|distante|contramao|nenhum|nenhuma|nem um nem outro|outr[oa]s? (?:plantao|plantoes|local|locais|lugar|"
    r"lugares|bairro|regiao|opcao|opcoes)|mais perto|tem outros?|ruim|dificil|complicado|"
    r"nao (?:da|dao|serve|servem|gostei|quero|consigo|rola|fica|ficam|sao|eh)( bom| bons)?)\b"
)
_VISITA = re.compile(r"\b(?:visitar|visita|plantao|stand)\b")
_ONDE = re.compile(r"\b(?:onde|aonde|endereco|localizacao|como (?:chego|faco))\b")


def _preparar(texto: str) -> str:
    """Sem acento, em minúsculas e com as horas numa forma só."""
    texto = re.sub(r"\bé\b", "eh", unicodedata.normalize("NFC", texto), flags=re.IGNORECASE)
    texto = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    texto = re.sub(r"[ \t]+", " ", texto)
    texto = re.sub(r"\b(?:" + "|".join(_NUMEROS) + r")\b", lambda m: _NUMEROS[m.group()], texto)
    texto = _CUMPRIMENTO.sub(" ", texto)
    sem_data = _DATA.sub(" ", texto)
    for padrao, forma in _FORMAS_DA_HORA:
        sem_data = padrao.sub(forma, sem_data)
    return sem_data


def dias_citados(texto: str, hoje: date) -> tuple[date, ...]:
    """Os dias escritos no texto ("segunda-feira, 28/12", "28/12", "segunda"), a partir de hoje.

    Com a data, vale a data, no ano mais perto de hoje; dia que já passou fica
    de fora. Só o nome do dia vale a próxima vez dele.
    """
    dobrado = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    dias: list[date] = []
    datas = _DATA.findall(dobrado)
    if datas:
        for dia, mes in datas:
            opcoes = []
            for ano in (hoje.year - 1, hoje.year, hoje.year + 1):
                try:
                    opcoes.append(date(ano, int(mes), int(dia)))
                except ValueError:
                    continue
            if opcoes:
                dias.append(min(opcoes, key=lambda d: abs(d - hoje)))
    else:
        for nome in _DIA.findall(_FAIXA_DE_DIAS.sub(" ", dobrado)):
            dias.append(hoje + timedelta(days=(_SEMANA.index(nome) - hoje.weekday()) % 7))
    return tuple(dict.fromkeys(d for d in dias if d >= hoje))


def nome_do_dia(dia: date) -> str:
    """ "segunda-feira, 28/12", sempre em minúsculas."""
    return f"{NOMES_DIAS[dia.weekday()]}, {dia:%d/%m}"


def periodo_do_horario(horario: str) -> str:
    return next(p for p, horarios in HORARIOS_POR_PERIODO.items() if horario in horarios)


def _horario(hora: str, minuto: str, quando: str | None, opcoes: Sequence[str]) -> str | None:
    """A opção que casa com a hora dita; "7" e "7 da noite" casam com 19h."""
    h = int(hora)
    candidatas = [h] if quando == "manha" else [h + 12 if h < 12 else h] if quando else [h, h + 12]
    for candidata in candidatas:
        escrito = f"{candidata}h" + ("" if minuto == "00" else minuto)
        if escrito in opcoes:
            return escrito
    return None


def _horarios_na_oracao(oracao: str, opcoes: Sequence[str]) -> list[str]:
    limpa = _LIMITE.sub(" ", oracao)
    ditos = [(h, m, q) for h, m, q in _HORA_ESCRITA.findall(limpa)]
    ditos += [(a or b, "00", q or r) for a, q, b, r in _HORA_SOLTA.findall(limpa)]
    if not ditos:
        # "19" sozinho responde; "1" e "2" sozinhos podem ser a ordem da opção.
        resto = " ".join(_NEUTRO.sub(" ", limpa).split())
        if re.fullmatch(r"\d{1,2}", resto) and int(resto) > 2:
            ditos = [(resto, "00", None)]
    achados = (_horario(h, m, q or None, opcoes) for h, m, q in ditos)
    return list(dict.fromkeys(a for a in achados if a))


def _locais_no_texto(texto: str, locais: Sequence[str], parcial: bool = False) -> list[str]:
    """Plantões citados, na ordem do texto. parcial: "no Guido" vale Guido Caloi."""
    achados: dict[str, int] = {}
    for local in locais:
        nome = _preparar(local)
        formas = [nome]
        if parcial:
            outros = " ".join(_preparar(l) for l in locais if l != local).split()
            formas += [p for p in nome.split() if len(p) >= 5 and p not in outros]
        posicoes = [m.start() for f in formas if (m := re.search(rf"\b{re.escape(f)}\b", texto))]
        if posicoes:
            achados[local] = min(posicoes)
    return sorted(achados, key=lambda l: achados[l])


# --- releitura da conversa --------------------------------------------------------


def ler_escolha(
    falas: Iterable[tuple[str, str | None]], novas: Sequence[str | None], enderecos: Mapping[str, str], hoje: date
) -> EscolhaDaVisita:
    """O estado da visita depois da conversa inteira.

    falas são (autor, texto) em ordem, antes das novas; enderecos, os plantões
    da agenda com o endereço.
    """
    estado = EscolhaDaVisita()
    for autor, texto in _turnos([*falas, *(("lead", t) for t in novas)]):
        if autor == "agente":
            estado = _depois_do_agente(estado, texto, enderecos, hoje)
        elif autor == "lead":
            estado = _depois_do_lead(estado, texto, tuple(enderecos), hoje)
        else:
            # A corretora entrou: "o primeiro" não responde mais ao agente.
            estado = replace(estado, pendente=None)
    return estado


def _turnos(falas: Iterable[tuple[str, str | None]]) -> list[tuple[str, str]]:
    """Balões seguidos do agente viram uma fala só: a pergunta pode vir longe das opções.

    As do lead ficam separadas: em "19h" e depois "aliás, prefiro de manhã",
    vale a última.
    """
    turnos: list[tuple[str, str]] = []
    for autor, texto in falas:
        if not texto:
            continue
        if turnos and autor != "lead" and turnos[-1][0] == autor:
            turnos[-1] = (autor, f"{turnos[-1][1]}\n{texto}")
        else:
            turnos.append((autor, texto))
    return turnos


def _depois_do_agente(
    estado: EscolhaDaVisita, texto: str, enderecos: Mapping[str, str], hoje: date
) -> EscolhaDaVisita:
    preparado = _preparar(texto)
    horarios = tuple(
        dict.fromkeys(
            h for hora, minuto, quando in _HORA_ESCRITA.findall(preparado)
            if (h := _horario(hora, minuto, quando or None, HORARIOS_OFERECIDOS))
        )
    )  # fmt: skip
    locais = _locais_oferecidos(preparado, enderecos)
    if horarios:
        # Repetir o horário escolhido confirma; oferecer outros reabre a escolha.
        if estado.horario not in horarios:
            estado = replace(estado, horario=None, horarios_oferecidos=horarios)
        elif not set(horarios) <= set(estado.horarios_oferecidos):
            estado = replace(estado, horarios_oferecidos=horarios)
    if locais:
        estado = replace(estado, locais_oferecidos=locais)
    if (horarios or locais) and (dias := dias_citados(texto, hoje)):
        estado = replace(estado, dias=dias)
    return replace(estado, pendente=_pergunta_em_aberto(preparado, estado, horarios, locais), onde_fica=False, citado=None)


def _locais_oferecidos(preparado: str, enderecos: Mapping[str, str]) -> tuple[str, ...]:
    """Plantões que o agente ofereceu; região com o mesmo nome (o lançamento) não conta."""
    citados = _locais_no_texto(preparado, tuple(enderecos))
    if re.search(r"\bplantoes\b", preparado):
        return tuple(citados)
    ceps = {local: re.search(r"\d{5}-\d{3}", endereco) for local, endereco in enderecos.items()}
    frases = [f for f in re.split(r"[.!?\n]+", preparado) if re.search(r"\bplantao\b", f)]
    return tuple(
        local
        for local in citados
        if ((cep := ceps[local]) and cep.group() in preparado) or any(_locais_no_texto(f, [local]) for f in frases)
    )


def _pergunta_em_aberto(
    preparado: str, estado: EscolhaDaVisita, horarios: Sequence[str], locais: Sequence[str]
) -> str | None:
    perguntas = re.findall(r"[^.!?\n]+\?", preparado)
    ultima = perguntas[-1] if perguntas else ""
    if len(set(_PERIODO.findall(ultima))) >= 2:
        return None
    if _FALA_DE_LOCAL.search(ultima) and estado.locais_oferecidos:
        return LOCAL
    if _FALA_DE_HORARIO.search(ultima) and estado.horarios_oferecidos:
        return HORARIO
    if locais and horarios and estado.horario is None:
        # Ofereceu os dois juntos: a pergunta é sobre o que veio por último.
        ultimo_local = max(preparado.rfind(_preparar(l)) for l in locais)
        ultima_hora = max(m.start() for m in _HORA_ESCRITA.finditer(preparado))
        return LOCAL if ultimo_local > ultima_hora else HORARIO
    if locais:
        return LOCAL
    if horarios and estado.horario is None:
        return HORARIO
    return estado.pendente


def _depois_do_lead(estado: EscolhaDaVisita, texto: str, locais: Sequence[str], hoje: date) -> EscolhaDaVisita:
    preparado = _preparar(texto)
    partes = oracoes(preparado)
    estado = _mudou_de_ideia(estado, texto, partes, hoje)
    estado = _recusa(estado, partes, locais)
    horarios: set[str] = set()
    escolhidos: set[str] = set()
    citado = None
    for oracao, pergunta in partes:
        nomes = _locais_no_texto(oracao, locais, parcial=bool(estado.locais_oferecidos))
        # Antes da oferta, o nome só é plantão junto de "visitar" ou "plantão":
        # Interlagos também é região, e Guido Caloi, o lançamento.
        do_plantao = bool(nomes) and bool(estado.locais_oferecidos or _VISITA.search(oracao))
        if _ONDE.search(oracao) or (pergunta and "pode ser" not in oracao):
            citado = nomes[0] if do_plantao and len(nomes) == 1 and not _ROTINA.search(oracao) else citado
            continue
        if _NEGACAO.search(oracao) or _ROTINA.search(oracao):
            continue
        if do_plantao:
            escolhidos.update(nomes)
        horarios.update(_horarios_ditos(estado, oracao))
        campo, opcao = _pela_ordem(estado, oracao, bool(nomes))
        if campo == HORARIO:
            horarios.add(opcao)
        elif campo == LOCAL:
            escolhidos.add(opcao)
    if len(horarios) == 1:
        horario = horarios.pop()
        estado = replace(estado, horario=horario)
        if estado.horarios_oferecidos and periodo_do_horario(horario) not in map(
            periodo_do_horario, estado.horarios_oferecidos
        ):
            # Outro período: o dia oferecido pode não ter plantão nele.
            estado = replace(estado, dias=(), horarios_oferecidos=())
    elif horarios:
        estado = replace(estado, horario=None)
    if len(escolhidos) == 1:
        local = escolhidos.pop()
        estado = replace(estado, local=local, recusados=estado.recusados - {local})
    elif escolhidos:
        estado = replace(estado, local=None)
    # Valem até o agente responder, mesmo com outra mensagem do lead no meio.
    onde_fica = estado.onde_fica or any(_ONDE.search(o) for o, _ in partes)
    return replace(estado, onde_fica=onde_fica, citado=citado or estado.citado)


def _horarios_ditos(estado: EscolhaDaVisita, oracao: str) -> list[str]:
    if estado.horarios_oferecidos:
        return _horarios_na_oracao(oracao, estado.horarios_oferecidos) or (
            # Fora da oferta, só a hora escrita por inteiro ("prefiro 11h").
            _horarios_na_oracao(oracao, HORARIOS_OFERECIDOS) if _HORA_ESCRITA.search(oracao) else []
        )
    # Antes da oferta, a hora vale se é da visita ("quero visitar às 19h") ou
    # se a oração é só ela ("às 19h"), resposta à pergunta do período.
    resto = _HORA_SOLTA.sub(" ", _HORA_ESCRITA.sub(" ", oracao))
    if _VISITA.search(oracao) or not _NEUTRO.sub(" ", resto).strip():
        return _horarios_na_oracao(oracao, HORARIOS_OFERECIDOS) if resto != oracao else []
    return []


def _pela_ordem(estado: EscolhaDaVisita, oracao: str, tem_nome: bool) -> tuple[str | None, str]:
    """ "O segundo", "tanto faz" e o "sim" à opção única: de qual pergunta e qual opção."""
    resto = " ".join(_NEUTRO.sub(" ", oracao).split())
    ordem = _ORDEM.fullmatch(resto)
    tanto_faz = _TANTO_FAZ.search(oracao)
    # "Tanto faz o horário" responde ao horário, mesmo com o plantão em aberto.
    if _FALA_DE_HORARIO.search(oracao):
        campo = HORARIO
    elif _FALA_DE_LOCAL.search(oracao):
        campo = LOCAL
    else:
        campo = estado.pendente
    opcoes = {HORARIO: estado.horarios_oferecidos, LOCAL: estado.locais_oferecidos}.get(campo or "", ())
    if not opcoes or tem_nome:
        return None, ""
    if ordem:
        posicao = {"p": 0, "s": 1, "u": len(opcoes) - 1}[ordem.group(1)[0]]
        return (campo, opcoes[posicao]) if posicao < len(opcoes) else (None, "")
    if tanto_faz or (len(opcoes) == 1 and _ACEITA.fullmatch(oracao)):
        return campo, opcoes[0]
    return None, ""


def _mudou_de_ideia(
    estado: EscolhaDaVisita, texto: str, partes: Sequence[tuple[str, bool]], hoje: date
) -> EscolhaDaVisita:
    """Outro período ou outro dia depois da oferta reabre o que dependia dele."""
    if any(_NEGACAO.search(o) or _ROTINA.search(o) for o, _ in partes):
        return estado
    periodos = {p for o, _ in partes for p in _PERIODO.findall(o)}
    if len(periodos) == 1 and estado.horarios_oferecidos:
        if not periodos & {periodo_do_horario(h) for h in estado.horarios_oferecidos}:
            estado = replace(estado, dias=(), horario=None, horarios_oferecidos=(), pendente=None)
    pedidos = dias_citados(texto, hoje)
    if pedidos and estado.dias and not set(pedidos) & set(estado.dias):
        estado = replace(estado, dias=())
    return estado


def _recusa(estado: EscolhaDaVisita, partes: Sequence[tuple[str, bool]], locais: Sequence[str]) -> EscolhaDaVisita:
    """Plantões recusados: os citados na recusa ou, sem nome, todos os oferecidos."""
    if not estado.locais_oferecidos:
        return estado
    recusados = set(estado.recusados)
    for oracao, _ in partes:
        if not _RECUSA.search(oracao) and not _NEGACAO.search(oracao):
            continue
        nomes = _locais_no_texto(oracao, locais, parcial=True)
        if nomes:
            # "Moro longe de Interlagos" não recusa o plantão de lá.
            recusados.update(() if re.search(r"\bmoro\b", oracao) else nomes)
        elif _RECUSA.search(oracao) and not _FALA_DE_HORARIO.search(oracao) and (
            estado.pendente == LOCAL or _FALA_DE_LOCAL.search(oracao) or re.search(r"\b(?:longe|contramao)\b", oracao)
        ):
            recusados.update(estado.locais_oferecidos)
    local = None if estado.local in recusados else estado.local
    return replace(estado, recusados=frozenset(recusados), local=local)
