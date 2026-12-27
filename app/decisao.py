"""O que o agente faz com os sinais lidos: uma tabela de sinal + etapa, sem IA e sem texto.

decidir() recebe os sinais (app/leitura.py), o andamento e a ficha, e devolve o
próximo andamento, a passagem (se houver) e as falas, na ordem. Cada fala é o
nome de um texto de app/prompts/textos.md; só REDACAO é escrita pela IA.

A ordem no turno: passar, contar, esfriar ou avançar, responder ao que ele
perguntou e, no fim, uma única pergunta. As regras que a corretora aprova
(quem passa, em que vez) estão em app/regras.py.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from app import andamento as e
from app import regras
from app.andamento import Andamento
from app.dados import HORARIOS_POR_PERIODO, LOCAIS_PRIORITARIOS, Agenda, nome_do_dia, periodo_do_horario
from app.guardrails import HandoffReason
from app.leitura import NAO_ENTENDIDO, RECUSOU, Sinal

# Falas montadas pelo código com mais que um texto fixo (app/textos.py).
ABERTURA = "abertura"
EXPLICACAO = "explicacao"
LISTA = "lista_documentos"
REGIAO = "regiao"
# Escrita pela IA: acolher, ou responder só com os dados do turno.
REDACAO = "redacao"

PERGUNTAS = (
    "pergunta_valor", "pergunta_endereco", "pergunta_regiao", "pergunta_documentos",
    "medo_de_golpe", "pergunta_robo", "outro_assunto",
)  # fmt: skip
# Depois da despedida, só isto não reabre a conversa.
NAO_REABRE = frozenset({"aceita", "desiste", "pede_para_parar", NAO_ENTENDIDO})
ANALISE, VISITA = "analise", "visita"
_PERIODO_DITO = {"manha": "de manhã", "tarde": "à tarde", "noite": "à noite"}
# O contato anterior nos campos da ficha.
_CONTATO = {
    "primeiro_contato": {"estagio": "primeiro_contato", "contato_anterior": False},
    "ja_visitou": {"estagio": "ja_visitou", "contato_anterior": True},
    "ja_fez_analise": {"estagio": "ja_fez_analise", "contato_anterior": True},
    "ja_conversou": {"contato_anterior": True},
}
# O que conta como avanço: mudou, a conversa andou.
_AVANCO = (
    "etapa", "quer", "periodo", "dia", "horario", "plantao", "plantoes_oferecidos",
    "preferencia", "recusou_analise", "recusou_visita",
)  # fmt: skip


@dataclass(frozen=True)
class Fala:
    chave: str
    dados: Mapping[str, Any] = field(default_factory=dict)
    # A mesma pergunta de outro jeito: a anterior não funcionou.
    de_novo: bool = False


@dataclass(frozen=True)
class Decisao:
    """Sem motivo e sem falas, o agente fica em silêncio."""

    andamento: Andamento
    falas: tuple[Fala, ...] = ()
    # Campos novos da ficha do lead (repositorio.CAMPOS_DO_LEAD).
    ficha: Mapping[str, Any] = field(default_factory=dict)
    motivo: HandoffReason | None = None
    detalhe: Mapping[str, str] | None = None


class _Passa(Exception):
    """A visita foi escolhida, ou nenhum horário serve: a conversa passa."""

    def __init__(self, motivo: HandoffReason, detalhe: Mapping[str, str]):
        self.motivo, self.detalhe = motivo, detalhe


def decidir(
    sinais: Sequence[Sinal],
    andamento: Andamento,
    ficha: Mapping[str, Any],
    agenda: Agenda,
    *,
    anexo: bool = False,
    audio: bool = False,
) -> Decisao:
    """anexo: veio imagem ou documento. audio: veio áudio; sozinho, sinais vem vazio."""
    novos = _ficha(sinais, ficha)

    motivo = HandoffReason.DOCUMENTS if anexo else _motivo_da_passagem(sinais)
    if motivo is not None:
        return Decisao(andamento, ficha=novos, motivo=motivo)

    s = _Sinais(sinais)
    antes = andamento
    if antes.etapa == e.ENCERRADA:
        if not audio and s.nomes <= NAO_REABRE:
            return Decisao(antes, ficha=novos)
        antes = replace(antes, etapa=antes.etapa_anterior or e.CONTATO, etapa_anterior=None)

    if s.tem("pede_para_parar"):
        return _despedida(antes, novos)
    if antes.etapa == e.INICIO:
        return _abertura(s, antes, novos, agenda)
    if audio and not sinais:
        return _audio(antes)

    a = replace(antes, convidou_visita=False, perguntas_abertas=())
    # As de antes da abertura são respondidas agora, com as deste turno.
    perguntas = dict([*(p.partition("=")[::2] for p in antes.perguntas_abertas), *s.perguntas()])
    if "pergunta_valor" in perguntas:
        a = replace(a, perguntas_valor=a.perguntas_valor + 1)
    a = _recusas(s, a)
    if _insistiu_em_valor(a, "pergunta_valor" in perguntas):
        return Decisao(a, ficha=novos, motivo=HandoffReason.INSISTED_ON_PRICE)

    if s.tem("desiste") and not s.tem("pede_visita", "escolhe_analise"):
        a = replace(a, desistencias=a.desistencias + 1)
        if a.desistencias > regras.DESISTENCIAS_COM_CONVITE or not _pode_convidar(a):
            return _despedida(a, novos)
        return _acolhe("desiste", a, novos, perguntas, convida=True)
    if s.tem("adia") and not s.tem("pede_visita", "escolhe_analise", "horario", "plantao"):
        a = replace(a, adiamentos=a.adiamentos + 1)
        convida = a.adiamentos <= regras.ADIAMENTOS_COM_CONVITE and _pode_convidar(a)
        return _acolhe("adia", a, novos, perguntas, convida=convida)

    tudo = {**ficha, **novos}
    try:
        a, falas = _avanca(s, a, antes, tudo, bool(novos), perguntas, agenda)
    except _Passa as passa:
        return Decisao(a, ficha=novos, motivo=passa.motivo, detalhe=passa.detalhe)

    andou = bool(novos) or any(getattr(a, c) != getattr(antes, c) for c in _AVANCO)
    # Prometeu mandar os documentos: não é avanço, mas também não travou.
    promete = s.tem("documentos")
    esperando = antes.etapa == e.DOCUMENTOS and s.tem("aceita")
    if promete and antes.etapa != e.DOCUMENTOS:
        falas = [Fala("aguarda_documentos"), *falas]
    if andou or perguntas or promete or esperando:
        a = replace(a, sem_avanco=0)
    else:
        a = replace(a, sem_avanco=a.sem_avanco + 1)
        if a.sem_avanco >= regras.SEM_AVANCO_PASSA_NO:
            return Decisao(a, ficha=novos, motivo=HandoffReason.BLOCKED_DRAFT)
        falas = [*falas[:-1], replace(falas[-1], de_novo=True)]
    # A resposta só traz a própria pergunta se não apagar a explicação nem a lista.
    so_pergunta = len(falas) == 1 and falas[0].chave not in (EXPLICACAO, LISTA)
    respostas, a, pergunta_junto = _responde(perguntas, a, antes, tudo, agenda, so_pergunta)
    if pergunta_junto:
        falas = []
    return Decisao(a, (*respostas, *falas), novos)


# --- leitura dos sinais --------------------------------------------------------


class _Sinais:
    def __init__(self, sinais: Sequence[Sinal]):
        self._sinais = sinais
        self._valem = [s for s in sinais if s.modo not in ("nega", "passado") and s.de_quem != "outra_pessoa"]
        self.nomes = {s.nome for s in sinais}

    def tem(self, *nomes: str) -> bool:
        """Algum destes sinais vale agora: não foi negado, não é passado nem de quem está fora da compra."""
        return any(s.nome in nomes for s in self._valem)

    def valor(self, nome: str) -> str | None:
        return next((s.valor for s in self._valem if s.nome == nome), None)

    def negados(self, nome: str) -> list[str]:
        return [s.valor for s in self._sinais if s.nome == nome and s.modo == "nega"]

    def nega(self, nome: str) -> bool:
        return bool(self.negados(nome))

    def desfeitos(self) -> set[str]:
        return {s.valor for s in self._sinais if s.nome == "mudou_de_ideia"}

    def perguntas(self) -> list[tuple[str, str]]:
        return [(s.nome, s.valor) for s in self._sinais if s.nome in PERGUNTAS and s.modo != "nega"]


def _motivo_da_passagem(sinais: Sequence[Sinal]) -> HandoffReason | None:
    motivos = {s.nome: m for s in sinais if (m := regras.motivo_da_passagem(s.nome, s.modo, s.de_quem))}
    return next((motivos[nome] for nome in regras.PASSAGENS if nome in motivos), None)


def _ficha(sinais: Sequence[Sinal], ficha: Mapping[str, Any]) -> dict[str, Any]:
    """Os campos da ficha que estes sinais mudam."""
    novos: dict[str, Any] = {}
    for sinal in sinais:
        # Pergunta, dúvida e vínculo antigo não são fato; o contato anterior é passado por natureza.
        modos = ("afirma", "passado") if sinal.nome in ("contato_anterior", "motivo_contato") else ("afirma",)
        if sinal.modo not in modos or sinal.de_quem == "outra_pessoa":
            continue
        junto = sinal.de_quem == "compra_junto"
        match sinal.nome:
            case "composicao":
                novos["composicao_renda"] = sinal.valor
            case "vinculo" if junto:
                novos["vinculo_outra_pessoa"] = sinal.valor
                # Quem compra junto foi citado: a compra é a dois.
                novos.setdefault("composicao_renda", "composta")
            case "vinculo":
                novos["vinculo"] = sinal.valor
            case "renda" if not junto:
                novos["renda_bruta"] = float(sinal.valor)
            case "regiao_atual" | "regiao_interesse":
                novos[sinal.nome] = sinal.valor
            case "contato_anterior":
                novos.update(_CONTATO[sinal.valor])
            case "motivo_contato":
                novos.update(motivo_contato_anterior=sinal.valor, contato_anterior=True)
    return {campo: valor for campo, valor in novos.items() if ficha.get(campo) != valor}


def _recusas(s: _Sinais, a: Andamento) -> Andamento:
    if s.nega("pede_visita"):
        a = replace(a, recusou_visita=True, quer=None if a.quer == VISITA else a.quer)
    if s.nega("escolhe_analise"):
        a = replace(a, recusou_analise=True, quer=None if a.quer == ANALISE else a.quer)
    return a


def _insistiu_em_valor(a: Andamento, perguntou: bool) -> bool:
    if not perguntou:
        return False
    recusou_tudo = a.recusou_analise and a.recusou_visita
    limite = regras.VALOR_PASSA_SE_RECUSOU_TUDO_NA if recusou_tudo else regras.VALOR_PASSA_NA
    return a.perguntas_valor >= limite


# --- turnos que não seguem o roteiro -------------------------------------------


def _abertura(s: _Sinais, a: Andamento, novos: dict[str, Any], agenda: Agenda) -> Decisao:
    """A abertura é sempre igual; o que ele pediu antes dela fica guardado."""
    periodo, dia, plantao = s.valor("periodo"), s.valor("dia"), s.valor("plantao")
    a = replace(
        a,
        etapa=e.ABERTURA,
        quer=VISITA if s.tem("pede_visita") else ANALISE if s.tem("escolhe_analise") else None,
        periodo=periodo,
        dia=agenda.data(dia) if dia else None,
        dia_pedido=bool(dia),
        plantao=plantao if plantao != RECUSOU else None,
        preferencia=s.valor("preferencia"),
        perguntas_abertas=tuple("=".join(p) for p in s.perguntas()),
    )
    return Decisao(a, (Fala(ABERTURA),), novos)


def _audio(a: Andamento) -> Decisao:
    a = replace(a, audios=a.audios + 1)
    if a.audios >= regras.AUDIO_PASSA_NO:
        return Decisao(a, motivo=HandoffReason.BLOCKED_DRAFT)
    return Decisao(a, (Fala("pede_para_escrever"),))


def _despedida(a: Andamento, novos: dict[str, Any]) -> Decisao:
    volta = e.CONTATO if a.etapa == e.INICIO else a.etapa
    return Decisao(replace(a, etapa=e.ENCERRADA, etapa_anterior=volta), (Fala("despedida"),), novos)


def _pode_convidar(a: Andamento) -> bool:
    return a.quer != VISITA and not a.recusou_visita


def _acolhe(
    assunto: str, a: Andamento, novos: dict[str, Any], perguntas: Mapping[str, str], convida: bool
) -> Decisao:
    """Acolhe quem esfriou, sem a pergunta da etapa: no máximo, o convite."""
    assuntos = [assunto, *(p for p in perguntas if p not in ("pergunta_valor", "pergunta_robo"))]
    falas = [Fala("pergunta_robo")] if "pergunta_robo" in perguntas else []
    if "pergunta_valor" in perguntas:
        falas.append(Fala("valor_1" if a.perguntas_valor == 1 else "valor_2"))
    falas.append(Fala(REDACAO, {"assuntos": tuple(assuntos)}))
    if convida:
        falas.append(Fala("convite_visita"))
    return Decisao(replace(a, convidou_visita=convida, sem_avanco=0), tuple(falas), novos)


# --- roteiro, análise e visita -------------------------------------------------


def _avanca(
    s: _Sinais,
    a: Andamento,
    antes: Andamento,
    ficha: Mapping[str, Any],
    contou_algo: bool,
    perguntas: Mapping[str, str],
    agenda: Agenda,
) -> tuple[Andamento, list[Fala]]:
    """O próximo andamento e a pergunta que leva até ele."""
    falou_de_visita = s.tem("periodo", "dia", "plantao", "horario")
    if s.tem("pede_visita"):
        a = replace(a, quer=VISITA, recusou_visita=False)
    elif s.tem("escolhe_analise"):
        a = replace(a, quer=ANALISE, recusou_analise=False)
    elif antes.convidou_visita and (falou_de_visita or s.tem("aceita", "tanto_faz")):
        a = replace(a, quer=VISITA)
    elif a.quer is None and antes.etapa == e.CAMINHO and falou_de_visita:
        a = replace(a, quer=VISITA)
    elif a.quer is None and antes.etapa == e.CAMINHO and s.tem("tanto_faz") and regras.TANTO_FAZ_ESCOLHE:
        a = replace(a, quer=ANALISE)  # a primeira das duas oferecidas
    elif a.quer is None and antes.etapa == e.CAMINHO and a.recusou_visita and not a.recusou_analise and s.tem("aceita"):
        a = replace(a, quer=ANALISE)
    elif "caminho" in s.desfeitos():
        a = replace(a, quer=None)
    # Pedir os documentos é o começo da análise, menos para quem já quer a visita.
    if "pergunta_documentos" in perguntas and a.quer is None:
        a = replace(a, quer=ANALISE)

    if a.quer == VISITA:
        return _visita(s, a, antes, agenda)
    # Dia, período ou plantão dito fora da visita fica guardado para ela.
    a = _guarda(s, a, agenda)
    if a.quer == ANALISE:
        return _analise(a, antes, ficha, s, "pergunta_documentos" in perguntas)
    return _roteiro(a, antes, ficha, contou_algo, s)


def _guarda(s: _Sinais, a: Andamento, agenda: Agenda) -> Andamento:
    dia, plantao = s.valor("dia"), s.valor("plantao")
    return replace(
        a,
        periodo=s.valor("periodo") or a.periodo,
        dia=agenda.data(dia) if dia else a.dia,
        dia_pedido=bool(dia) or a.dia_pedido,
        plantao=plantao if plantao and plantao != RECUSOU else a.plantao,
        preferencia=s.valor("preferencia") or a.preferencia,
    )


def _analise(
    a: Andamento, antes: Andamento, ficha: Mapping[str, Any], s: _Sinais, pediu_a_lista: bool
) -> tuple[Andamento, list[Fala]]:
    if antes.etapa == e.DOCUMENTOS:
        if s.tem("aceita", "documentos"):
            return replace(a, etapa=e.DOCUMENTOS), [Fala("aguarda_documentos")]
        return replace(a, etapa=e.DOCUMENTOS), [Fala("pergunta_documentos")]
    if not ficha.get("vinculo"):
        chave = "pergunta_vinculo_lista" if pediu_a_lista else "pergunta_vinculo"
        return replace(a, etapa=e.VINCULO), [Fala(chave)]
    return replace(a, etapa=e.DOCUMENTOS), [_lista(ficha), Fala("pergunta_documentos")]


def _lista(ficha: Mapping[str, Any]) -> Fala:
    return Fala(LISTA, {c: ficha.get(c) for c in ("vinculo", "composicao_renda", "vinculo_outra_pessoa")})


def _roteiro(
    a: Andamento, antes: Andamento, ficha: Mapping[str, Any], contou_algo: bool, s: _Sinais
) -> tuple[Andamento, list[Fala]]:
    if not a.explicacao_enviada:
        # Ele pode responder sem dizer se já houve contato; aí não se grava nada disso.
        respondeu = contou_algo and antes.etapa == e.CONTATO
        if not (respondeu or "contato_anterior" in s.nomes or ficha.get("contato_anterior") is not None):
            return replace(a, etapa=e.CONTATO), [Fala("pergunta_contato")]
        a = replace(a, explicacao_enviada=True)
        if not ficha.get("composicao_renda"):
            # A explicação já termina com a pergunta 3.
            return replace(a, etapa=e.RENDA), [Fala(EXPLICACAO, {"com_pergunta": True})]
        a, falas = _proxima_pergunta(a, ficha)
        return a, [Fala(EXPLICACAO, {"com_pergunta": False}), *falas]
    return _proxima_pergunta(a, ficha)


def _proxima_pergunta(a: Andamento, ficha: Mapping[str, Any]) -> tuple[Andamento, list[Fala]]:
    if not ficha.get("composicao_renda"):
        return replace(a, etapa=e.RENDA), [Fala("pergunta_renda")]
    if not ficha.get("vinculo"):
        return replace(a, etapa=e.VINCULO), [Fala("pergunta_vinculo")]
    a = replace(a, etapa=e.CAMINHO)
    # Quem já recusou um dos caminhos só ouve o outro.
    if a.recusou_visita and not a.recusou_analise:
        return a, [Fala("pergunta_so_analise")]
    if a.recusou_analise and not a.recusou_visita:
        return replace(a, convidou_visita=True), [Fala("convite_visita")]
    return a, [Fala("pergunta_caminho")]


def _visita(s: _Sinais, a: Andamento, antes: Andamento, agenda: Agenda) -> tuple[Andamento, list[Fala]]:
    """Período, horário e plantão, nesta ordem, uma pergunta por vez. Nunca escolhe pelo lead."""
    tanto_faz = s.tem("tanto_faz") and regras.TANTO_FAZ_ESCOLHE
    if a.dia and a.dia <= agenda.hoje:  # a oferta venceu
        a = replace(a, dia=None, dia_pedido=False, horarios_oferecidos=(), horario=None)
    a = _desfaz(s.desfeitos(), a)
    horario, plantao, dia, periodo = (s.valor(n) for n in ("horario", "plantao", "dia", "periodo"))
    preferencia = s.valor("preferencia")
    a = replace(a, preferencia=preferencia or a.preferencia)

    # O plantão primeiro: a recusa vale para os que estavam oferecidos.
    if antes.etapa == e.V_PLANTAO and plantao is None:
        if tanto_faz or (s.tem("aceita") and len(a.plantoes_oferecidos) == 1):
            plantao = a.plantoes_oferecidos[0]
        elif preferencia and not s.negados("plantao") and horario is None:
            plantao = RECUSOU  # quer outro lugar
    recusados = [*s.negados("plantao"), *(a.plantoes_oferecidos if plantao == RECUSOU else ())]
    if recusados:
        a = replace(a, plantoes_recusados=tuple(dict.fromkeys([*a.plantoes_recusados, *recusados])))
        if a.plantao in recusados:
            a = replace(a, plantao=None)
    if plantao and plantao != RECUSOU:
        a = replace(a, plantao=plantao)

    if horario is None and tanto_faz and antes.etapa == e.V_HORARIO and a.horarios_oferecidos:
        horario = a.horarios_oferecidos[0]
    mudou = False
    if dia and agenda.data(dia) != a.dia:
        a, mudou = replace(a, dia=agenda.data(dia)), True
    if dia:
        a = replace(a, dia_pedido=True)
    if periodo and periodo != a.periodo:
        a, mudou = replace(a, periodo=periodo), True
    if horario and horario != RECUSOU:
        a = replace(a, horario=horario, periodo=periodo_do_horario(horario))
    elif mudou:
        fica = a.horario and periodo_do_horario(a.horario) == a.periodo
        a = replace(a, horarios_oferecidos=(), horario=a.horario if fica else None)

    if antes.etapa == e.V_PREFERENCIA and not (a.plantao and a.horario and a.dia):
        if preferencia or dia or periodo or plantao or tanto_faz or s.tem("regiao_interesse", "pergunta_regiao"):
            lugar = s.valor("regiao_interesse") or s.valor("pergunta_regiao")
            _sem_horario(a, lugar)
        return a, [Fala("pergunta_regiao_visita" if a.horario else "pergunta_preferencia")]
    if horario == RECUSOU and not mudou:
        if preferencia:
            _sem_horario(a)
        return replace(a, etapa=e.V_PREFERENCIA, horario=None), [Fala("pergunta_preferencia")]

    if a.periodo is None:
        if tanto_faz and antes.etapa == e.V_PERIODO:
            a = replace(a, periodo=agenda.primeiro_periodo(a.dia))
        elif preferencia:
            _sem_horario(a)
        else:
            return replace(a, etapa=e.V_PERIODO), [Fala("pergunta_periodo")]
    # O dia dito pelo lead vale sempre; o oferecido, só enquanto a oferta está de pé.
    pedido = a.dia if a.dia_pedido or a.horarios_oferecidos or a.horario else None
    quando = agenda.proximo(a.periodo, pedido, a.plantao)
    if quando is None:
        # Sem plantão no que ele pediu: quem combina é a corretora.
        _sem_horario(replace(a, horario=None))
    a = replace(a, dia=quando)
    if a.horario is None:
        opcoes = HORARIOS_POR_PERIODO[a.periodo]
        a = replace(a, etapa=e.V_HORARIO, horarios_oferecidos=opcoes)
        return a, [Fala("pergunta_horario", {"dia": nome_do_dia(quando), "um": opcoes[0], "outro": opcoes[1]})]
    if a.plantao is None:
        return _pergunta_plantao(a, antes, agenda)
    raise _Passa(
        HandoffReason.VISIT_CHOSEN, {"dia": nome_do_dia(quando), "horario": a.horario, "local": a.plantao}
    )


def _desfaz(desfeitos: set[str], a: Andamento) -> Andamento:
    """Desfazer o período ou o dia desfaz também o horário, que dependia deles."""
    if desfeitos & {"periodo", "dia", "horario"}:
        a = replace(a, horario=None)
    if "periodo" in desfeitos:
        a = replace(a, periodo=None, horarios_oferecidos=())
    if "dia" in desfeitos:
        a = replace(a, dia=None, dia_pedido=False, horarios_oferecidos=())
    if "plantao" in desfeitos:
        a = replace(a, plantao=None)
    return a


def _pergunta_plantao(a: Andamento, antes: Andamento, agenda: Agenda) -> tuple[Andamento, list[Fala]]:
    todos = agenda.plantoes(a.dia)
    livres = [p for p in todos if p not in a.plantoes_recusados]
    if not livres:
        if a.preferencia:
            _sem_horario(a)
        return replace(a, etapa=e.V_PREFERENCIA), [Fala("pergunta_regiao_visita")]
    # Os que não são prioritários, só depois de recusados os prioritários.
    oferta = tuple([p for p in todos[:LOCAIS_PRIORITARIOS] if p in livres] or livres)
    dados = {"dia": nome_do_dia(a.dia), "horario": a.horario, "plantoes": oferta}
    recusou_algum = len(a.plantoes_recusados) > len(antes.plantoes_recusados)
    chave = "pergunta_outros_plantoes" if recusou_algum else "pergunta_plantao"
    return replace(a, etapa=e.V_PLANTAO, plantoes_oferecidos=oferta), [Fala(chave, dados)]


def _sem_horario(a: Andamento, lugar: str | None = None) -> None:
    """Passa com tudo que o lead já disse sobre quando e onde, numa linha."""
    partes = [
        nome_do_dia(a.dia) if a.dia and (a.dia_pedido or a.horario) else None,
        f"às {a.horario}" if a.horario else _PERIODO_DITO.get(a.periodo or "") if not a.preferencia else None,
        f"no plantão de {a.plantao}" if a.plantao else None,
        a.preferencia,
        lugar if lugar != a.preferencia else None,
    ]
    texto = ", ".join(p for p in partes if p) or "qualquer dia e horário"
    raise _Passa(HandoffReason.NO_TIME_FITS, {"preferencia": texto})


# --- respostas às perguntas ----------------------------------------------------


def _responde(
    perguntas: Mapping[str, str],
    a: Andamento,
    antes: Andamento,
    ficha: Mapping[str, Any],
    agenda: Agenda,
    pode_perguntar: bool,
) -> tuple[list[Fala], Andamento, bool]:
    """As respostas, o andamento e se a última já traz a pergunta do turno."""
    falas: list[Fala] = []
    assuntos: list[str] = []
    pergunta_junto = False
    for nome, valor in perguntas.items():
        match nome:
            case "pergunta_robo":
                falas.append(Fala(nome))
            case "pergunta_endereco":
                locais = (a.plantao,) if a.plantao else tuple(agenda.plantoes()[:LOCAIS_PRIORITARIOS])
                falas.append(Fala(nome, {"plantoes": locais}))
            case "pergunta_regiao":
                falas.append(Fala(REGIAO, {"lugar": valor}))
            case "pergunta_documentos" if a.quer == VISITA:
                # Na visita, a lista vai junto, sem trocar de caminho.
                falas.append(_lista(ficha) if ficha.get("vinculo") else Fala("documentos_dependem"))
            case "pergunta_documentos" if antes.etapa == e.DOCUMENTOS:
                assuntos.append(nome)
            case "pergunta_documentos":
                pass  # a própria análise manda a lista ou pergunta o vínculo
            case "pergunta_valor":
                falas.append(Fala("valor_1" if a.perguntas_valor == 1 else "valor_2"))
            case _:
                assuntos.append(nome)
    if assuntos:
        falas.append(Fala(REDACAO, {"assuntos": tuple(assuntos)}))
    if not pode_perguntar:
        return falas, a, False
    if "medo_de_golpe" in perguntas and _pode_convidar(a):
        falas.append(Fala("convite_visita"))
        a, pergunta_junto = replace(a, convidou_visita=True), True
    elif "pergunta_valor" in perguntas and a.quer is None and a.explicacao_enviada and not (
        a.recusou_visita or a.recusou_analise
    ):
        # Os dois caminhos; antes da explicação, a pergunta 1 vem primeiro.
        falas.append(Fala("pergunta_caminho_valor"))
        a, pergunta_junto = replace(a, etapa=e.CAMINHO), True
    return falas, a, pergunta_junto
