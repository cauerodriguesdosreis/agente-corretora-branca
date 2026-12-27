"""A tabela sinal + etapa -> ação (app/decisao.py), sem IA e sem texto."""

from dataclasses import replace
from datetime import date

import pytest

from app import andamento as e
from app import regras
from app.andamento import Andamento
from app.dados import Agenda
from app.decisao import decidir
from app.fonte_dados import carregar_csvs
from app.guardrails import HandoffReason as Motivo
from app.leitura import RECUSOU, Sinal

HOJE = date(2027, 1, 5)  # terça
QUARTA, QUINTA, SABADO, DOMINGO = date(2027, 1, 6), date(2027, 1, 7), date(2027, 1, 9), date(2027, 1, 10)
AGENDA = Agenda(carregar_csvs(), HOJE)
TODOS = AGENDA.plantoes()
DOIS, OUTROS = tuple(TODOS[:2]), tuple(TODOS[2:])

EXPLICADO = Andamento(e.CAMINHO, explicacao_enviada=True)
NO_PERIODO = Andamento(e.V_PERIODO, quer="visita")
NO_HORARIO = replace(NO_PERIODO, etapa=e.V_HORARIO, periodo="manha", dia=QUARTA, horarios_oferecidos=("9h", "11h"))
NO_PLANTAO = replace(NO_HORARIO, etapa=e.V_PLANTAO, horario="9h", plantoes_oferecidos=DOIS)
NOS_OUTROS = replace(NO_PLANTAO, plantoes_oferecidos=OUTROS, plantoes_recusados=DOIS)
CLT = {"contato_anterior": False, "composicao_renda": "individual", "vinculo": "clt"}


def s(nome, valor="", modo="afirma", de_quem="lead"):
    return Sinal(nome, valor, de_quem, modo)


def agir(andamento, *sinais, ficha=None, **extras):
    return decidir(sinais, andamento, ficha if ficha is not None else CLT, AGENDA, **extras)


def chaves(decisao):
    return [f.chave for f in decisao.falas]


# --- passar -------------------------------------------------------------------


@pytest.mark.parametrize("etapa", [x for x in e.ETAPAS])
def test_passar_vence_em_qualquer_etapa(etapa):
    feita = agir(Andamento(etapa), s("mei"), s("pergunta_valor"), s("pede_visita"))
    assert (feita.motivo, feita.falas) == (Motivo.MEI, ())


def test_prioridade_entre_dois_motivos_e_a_da_tabela():
    assert agir(EXPLICADO, s("irritacao"), s("restricao")).motivo is Motivo.NAME_RESTRICTION


@pytest.mark.parametrize(
    "sinal, passa",
    [
        (s("tem_imovel", modo="passado"), True),
        (s("mei", modo="passado"), False),
        (s("restricao", modo="incerto"), True),
        (s("mei", modo="nega"), False),
        (s("renda_especial", de_quem="outra_pessoa"), False),
        (s("renda_especial", de_quem="compra_junto"), True),
        (s("documentos", modo="depois"), False),
    ],
)
def test_quando_passa(sinal, passa):
    assert (agir(EXPLICADO, sinal).motivo is not None) is passa


def test_anexo_passa_por_documentos():
    assert agir(EXPLICADO, anexo=True).motivo is Motivo.DOCUMENTS


def test_promessa_de_documentos_agradece_e_continua():
    na_espera = agir(replace(EXPLICADO, etapa=e.DOCUMENTOS, quer="analise"), s("documentos", modo="depois"))
    assert (chaves(na_espera), na_espera.andamento.etapa) == (["aguarda_documentos"], e.DOCUMENTOS)
    assert chaves(agir(EXPLICADO, s("documentos", modo="depois"))) == ["aguarda_documentos", "pergunta_caminho"]


# --- roteiro ------------------------------------------------------------------


def test_primeira_mensagem_recebe_so_a_abertura_e_guarda_o_que_pediu():
    feita = agir(Andamento(), s("pergunta_valor"), s("pergunta_regiao", "Interlagos"), s("composicao", "individual"), ficha={})
    assert chaves(feita) == ["abertura"]
    assert feita.andamento.etapa == e.ABERTURA and feita.andamento.perguntas_valor == 0
    assert feita.ficha == {"composicao_renda": "individual"}

    depois = agir(feita.andamento, s("aceita"), ficha=feita.ficha)
    assert chaves(depois) == ["valor_1", "regiao", "pergunta_contato"]
    assert depois.andamento.perguntas_abertas == () and depois.andamento.perguntas_valor == 1


def test_visita_pedida_antes_da_abertura_vai_direto_para_a_visita():
    abriu = agir(Andamento(), s("pede_visita"), s("periodo", "tarde"), ficha={}).andamento
    feita = agir(abriu, s("aceita"), ficha={})
    assert chaves(feita) == ["pergunta_horario"] and feita.falas[0].dados["um"] == "14h"


@pytest.mark.parametrize(
    "andamento, sinais, ficha, falas, etapa",
    [
        (Andamento(e.ABERTURA), [s("aceita")], {}, ["pergunta_contato"], e.CONTATO),
        (Andamento(e.ABERTURA), [s("contato_anterior", "ja_visitou")], {}, ["explicacao"], e.RENDA),
        (Andamento(e.CONTATO), [s("contato_anterior", "primeiro_contato")], {}, ["explicacao"], e.RENDA),
        # Não disse se houve contato, mas respondeu.
        (Andamento(e.CONTATO), [s("regiao_atual", "Grajaú")], {}, ["explicacao"], e.RENDA),
        (Andamento(e.CONTATO), [s("contato_anterior", "ja_visitou")], {"composicao_renda": "individual"},
         ["explicacao", "pergunta_vinculo"], e.VINCULO),
        (replace(EXPLICADO, etapa=e.RENDA), [s("composicao", "individual")], {}, ["pergunta_vinculo"], e.VINCULO),
        (replace(EXPLICADO, etapa=e.RENDA), [s("composicao", "individual")], {"vinculo": "autonomo"},
         ["pergunta_caminho"], e.CAMINHO),
        (replace(EXPLICADO, etapa=e.VINCULO), [s("vinculo", "clt")], {"composicao_renda": "individual"},
         ["pergunta_caminho"], e.CAMINHO),
        (EXPLICADO, [s("escolhe_analise")], CLT, ["lista_documentos", "pergunta_documentos"], e.DOCUMENTOS),
        (EXPLICADO, [s("tanto_faz")], CLT, ["lista_documentos", "pergunta_documentos"], e.DOCUMENTOS),
        (Andamento(e.CONTATO), [s("escolhe_analise")], {}, ["pergunta_vinculo"], e.VINCULO),
        (replace(EXPLICADO, etapa=e.VINCULO, quer="analise"), [s("vinculo", "clt")], {},
         ["lista_documentos", "pergunta_documentos"], e.DOCUMENTOS),
        (EXPLICADO, [s("pergunta_documentos")], {}, ["pergunta_vinculo_lista"], e.VINCULO),
        (EXPLICADO, [s("pergunta_documentos")], CLT, ["lista_documentos", "pergunta_documentos"], e.DOCUMENTOS),
        (EXPLICADO, [s("pede_visita", modo="pergunta")], CLT, ["pergunta_periodo"], e.V_PERIODO),
        (replace(EXPLICADO, etapa=e.DOCUMENTOS, quer="analise"), [s("aceita")], CLT, ["aguarda_documentos"], e.DOCUMENTOS),
        (replace(EXPLICADO, etapa=e.DOCUMENTOS, quer="analise"), [s("pede_visita")], CLT, ["pergunta_periodo"], e.V_PERIODO),
    ],
)  # fmt: skip
def test_roteiro_e_analise(andamento, sinais, ficha, falas, etapa):
    feita = agir(andamento, *sinais, ficha=ficha)
    assert (chaves(feita), feita.andamento.etapa) == (falas, etapa)


def test_quem_recusou_um_caminho_so_ouve_o_outro():
    sem_visita = agir(EXPLICADO, s("pede_visita", modo="nega"))
    assert chaves(sem_visita) == ["pergunta_so_analise"]
    assert agir(sem_visita.andamento, s("aceita")).andamento.etapa == e.DOCUMENTOS
    sem_analise = agir(EXPLICADO, s("escolhe_analise", modo="nega"))
    assert chaves(sem_analise) == ["convite_visita"]
    assert agir(sem_analise.andamento, s("aceita")).andamento.etapa == e.V_PERIODO


def test_dados_de_quem_compra_junto_nao_viram_os_do_lead():
    feita = agir(replace(EXPLICADO, etapa=e.RENDA), s("vinculo", "autonomo", de_quem="compra_junto"),
                 s("renda", "2000.00", de_quem="compra_junto"), s("vinculo", "clt", de_quem="outra_pessoa"), ficha={})  # fmt: skip
    assert feita.ficha == {"vinculo_outra_pessoa": "autonomo", "composicao_renda": "composta"}


@pytest.mark.parametrize("modo", ["pergunta", "incerto", "passado", "nega"])
def test_so_o_que_ele_afirma_entra_na_ficha(modo):
    renda = replace(EXPLICADO, etapa=e.RENDA)
    assert agir(renda, s("composicao", "composta", modo), s("vinculo", "clt", modo), ficha={}).ficha == {}
    contato = agir(Andamento(e.CONTATO), s("contato_anterior", "ja_visitou", "passado"), ficha={})
    assert contato.ficha["contato_anterior"] is True


def test_visita_de_antes_ou_de_outra_pessoa_nao_e_pedido():
    for sinal in (s("pede_visita", modo="passado"), s("pede_visita", de_quem="outra_pessoa")):
        assert agir(EXPLICADO, sinal).andamento.quer is None


# --- visita -------------------------------------------------------------------


@pytest.mark.parametrize(
    "andamento, sinais, falas, etapa",
    [
        (NO_PERIODO, [s("periodo", "noite")], ["pergunta_horario"], e.V_HORARIO),
        (NO_PERIODO, [s("dia", "quinta")], ["pergunta_periodo"], e.V_PERIODO),
        (NO_PERIODO, [s("tanto_faz")], ["pergunta_horario"], e.V_HORARIO),
        (NO_HORARIO, [s("horario", "9h")], ["pergunta_plantao"], e.V_PLANTAO),
        (NO_HORARIO, [s("tanto_faz")], ["pergunta_plantao"], e.V_PLANTAO),
        (NO_HORARIO, [s("periodo", "tarde")], ["pergunta_horario"], e.V_HORARIO),
        (NO_HORARIO, [s("dia", "quinta")], ["pergunta_horario"], e.V_HORARIO),
        (NO_HORARIO, [s("horario", RECUSOU), s("periodo", "noite")], ["pergunta_horario"], e.V_HORARIO),
        (NO_HORARIO, [s("horario", RECUSOU)], ["pergunta_preferencia"], e.V_PREFERENCIA),
        (NO_HORARIO, [s("pergunta_endereco")], ["pergunta_endereco", "pergunta_horario"], e.V_HORARIO),
        (NO_HORARIO, [s("pergunta_valor")], ["valor_1", "pergunta_horario"], e.V_HORARIO),
        (NO_PLANTAO, [s("plantao", RECUSOU)], ["pergunta_outros_plantoes"], e.V_PLANTAO),
        (NOS_OUTROS, [s("plantao", RECUSOU)], ["pergunta_regiao_visita"], e.V_PREFERENCIA),
        (NO_PLANTAO, [s("mudou_de_ideia", "horario")], ["pergunta_horario"], e.V_HORARIO),
        (NO_PLANTAO, [s("escolhe_analise")], ["lista_documentos", "pergunta_documentos"], e.DOCUMENTOS),
    ],
)  # fmt: skip
def test_etapas_da_visita(andamento, sinais, falas, etapa):
    feita = agir(andamento, *sinais)
    assert (chaves(feita), feita.andamento.etapa, feita.motivo) == (falas, etapa, None)


@pytest.mark.parametrize(
    "andamento, sinais, detalhe",
    [
        (NO_PLANTAO, [s("plantao", DOIS[1])], {"dia": "quarta-feira, 06/01", "horario": "9h", "local": DOIS[1]}),
        (NO_PLANTAO, [s("tanto_faz")], {"dia": "quarta-feira, 06/01", "horario": "9h", "local": DOIS[0]}),
        # Não oferecido, mas existe: vale pelo nome.
        (NO_PLANTAO, [s("plantao", OUTROS[0])], {"dia": "quarta-feira, 06/01", "horario": "9h", "local": OUTROS[0]}),
        (replace(NO_HORARIO, plantao=DOIS[0]), [s("horario", "11h")],
         {"dia": "quarta-feira, 06/01", "horario": "11h", "local": DOIS[0]}),
        (NO_HORARIO, [s("horario", "9h"), s("dia", "quinta"), s("plantao", DOIS[0])],
         {"dia": "quinta-feira, 07/01", "horario": "9h", "local": DOIS[0]}),
    ],
)  # fmt: skip
def test_visita_escolhida_passa(andamento, sinais, detalhe):
    feita = agir(andamento, *sinais)
    assert (feita.motivo, feita.detalhe) == (Motivo.VISIT_CHOSEN, detalhe)


@pytest.mark.parametrize(
    "andamento, sinais, preferencia",
    [
        (NO_HORARIO, [s("horario", RECUSOU), s("preferencia", "17h")], "17h"),
        (NO_HORARIO, [s("horario", RECUSOU), s("preferencia", "17h"), s("dia", "quarta")], "quarta-feira, 06/01, 17h"),
        # Sábado à tarde e domingo só combinando com a corretora.
        (NO_PERIODO, [s("dia", "sabado"), s("periodo", "tarde")], "sábado, 09/01, à tarde"),
        (replace(NO_PERIODO, etapa=e.V_PREFERENCIA), [s("dia", "domingo"), s("periodo", "tarde")], "domingo, 10/01, à tarde"),
        (NOS_OUTROS, [s("plantao", RECUSOU), s("preferencia", "zona leste")], "quarta-feira, 06/01, às 9h, zona leste"),
        (replace(NOS_OUTROS, etapa=e.V_PREFERENCIA), [s("regiao_interesse", "Tatuapé")], "quarta-feira, 06/01, às 9h, Tatuapé"),
        (replace(NO_PERIODO, etapa=e.V_PREFERENCIA), [s("tanto_faz")], "qualquer dia e horário"),
    ],
)  # fmt: skip
def test_sem_horario_junta_tudo_que_ele_disse(andamento, sinais, preferencia):
    feita = agir(andamento, *sinais)
    assert (feita.motivo, feita.detalhe) == (Motivo.NO_TIME_FITS, {"preferencia": preferencia})


def test_dia_e_periodo_ditos_no_roteiro_valem_na_visita():
    guardou = agir(replace(EXPLICADO, etapa=e.RENDA), s("composicao", "individual"), s("dia", "sabado"),
                   s("periodo", "manha"), ficha={}).andamento  # fmt: skip
    feita = agir(guardou, s("pede_visita"))
    assert feita.falas[0].dados == {"dia": "sábado, 09/01", "um": "9h", "outro": "11h"}


def test_plantoes_oferecidos_sao_os_prioritarios_e_depois_os_outros():
    assert agir(NO_HORARIO, s("horario", "9h")).andamento.plantoes_oferecidos == DOIS
    assert agir(NO_PLANTAO, s("plantao", RECUSOU)).andamento.plantoes_oferecidos == OUTROS
    # Recusou só um: sobra o outro, e "pode ser" passa a ser escolha.
    sobrou = agir(NO_PLANTAO, s("plantao", DOIS[0], modo="nega")).andamento
    assert sobrou.plantoes_oferecidos == DOIS[1:]
    assert agir(sobrou, s("aceita")).detalhe["local"] == DOIS[1]


@pytest.mark.parametrize("andamento", [NO_HORARIO, NO_PLANTAO])
@pytest.mark.parametrize("nome", ["aceita", "nao_entendido", "pergunta_valor", "adia", "outro_assunto"])
def test_sem_escolha_a_visita_nao_passa(andamento, nome):
    assert agir(andamento, s(nome)).motivo is None


def test_oferta_vencida_e_refeita():
    velha = replace(NO_HORARIO, dia=HOJE)
    feita = agir(velha, s("aceita"))
    assert feita.falas[0].dados["dia"] == "quarta-feira, 06/01"


def test_tanto_faz_pode_ser_desligado_num_lugar_so(monkeypatch):
    monkeypatch.setattr(regras, "TANTO_FAZ_ESCOLHE", False)
    assert chaves(agir(NO_PLANTAO, s("tanto_faz"))) == ["pergunta_plantao"]


# --- valor, dúvidas e golpe ---------------------------------------------------


def test_valor_passa_na_terceira_e_conta_uma_vez_por_turno():
    a = Andamento(e.CONTATO)
    vistos = []
    for _ in range(3):
        feita = agir(a, s("pergunta_valor"), s("pergunta_valor"), ficha={})
        a = feita.andamento
        vistos.append((chaves(feita), feita.motivo))
    assert vistos == [
        (["valor_1", "pergunta_contato"], None),
        (["valor_2", "pergunta_contato"], None),
        ([], Motivo.INSISTED_ON_PRICE),
    ]


def test_valor_passa_na_segunda_se_recusou_analise_e_visita():
    recusou = replace(EXPLICADO, perguntas_valor=1, recusou_visita=True)
    assert agir(recusou, s("pergunta_valor")).motivo is None
    assert agir(recusou, s("pergunta_valor"), s("escolhe_analise", modo="nega")).motivo is Motivo.INSISTED_ON_PRICE


def test_valor_oferece_os_dois_caminhos_depois_da_explicacao():
    feita = agir(replace(EXPLICADO, etapa=e.RENDA), s("composicao", "individual"), s("pergunta_valor"), ficha={})
    assert (chaves(feita), feita.andamento.etapa) == (["valor_1", "pergunta_caminho_valor"], e.CAMINHO)
    # A explicação que sai neste turno não é trocada pela pergunta do valor.
    feita = agir(Andamento(e.CONTATO), s("contato_anterior", "primeiro_contato"), s("pergunta_valor"), ficha={})
    assert chaves(feita) == ["valor_1", "explicacao"]


def test_medo_de_golpe_acolhe_e_convida_e_o_sim_vira_visita():
    feita = agir(EXPLICADO, s("medo_de_golpe"))
    assert chaves(feita) == ["redacao", "convite_visita"]
    assert chaves(agir(feita.andamento, s("aceita"))) == ["pergunta_periodo"]
    assert chaves(agir(feita.andamento, s("periodo", "manha"))) == ["pergunta_horario"]
    # Um turno depois, o "sim" já não responde ao convite.
    depois = agir(feita.andamento, s("pergunta_robo")).andamento
    assert depois.convidou_visita is False


# --- esfriar, travar e silenciar ----------------------------------------------


def test_adiar_convida_uma_vez_e_depois_so_acolhe():
    primeira = agir(EXPLICADO, s("adia"))
    segunda = agir(primeira.andamento, s("adia"))
    assert [chaves(primeira), chaves(segunda)] == [["redacao", "convite_visita"], ["redacao"]]
    assert segunda.andamento.adiamentos == 2 and segunda.andamento.etapa == e.CAMINHO
    # Quem já está marcando a visita não precisa do convite.
    assert chaves(agir(NO_HORARIO, s("adia"))) == ["redacao"]


def test_desistir_convida_uma_vez_e_depois_se_despede():
    primeira = agir(EXPLICADO, s("desiste"))
    segunda = agir(primeira.andamento, s("desiste"))
    assert [chaves(primeira), chaves(segunda)] == [["redacao", "convite_visita"], ["despedida"]]
    assert (segunda.andamento.etapa, segunda.andamento.etapa_anterior) == (e.ENCERRADA, e.CAMINHO)


def test_depois_da_despedida_silencio_ate_ele_retomar():
    fim = agir(EXPLICADO, s("pede_para_parar")).andamento
    for nome in ("aceita", "pede_para_parar", "nao_entendido"):
        calado = agir(fim, s(nome))
        assert (calado.falas, calado.motivo, calado.andamento) == ((), None, fim)
    voltou = agir(fim, s("escolhe_analise"))
    assert voltou.andamento.etapa == e.DOCUMENTOS and voltou.andamento.etapa_anterior is None


def test_audio_pede_para_escrever_e_no_segundo_passa():
    primeiro = agir(EXPLICADO, audio=True)
    assert chaves(primeiro) == ["pede_para_escrever"]
    assert agir(primeiro.andamento, audio=True).motivo is Motivo.BLOCKED_DRAFT
    # Com texto junto, vale o texto.
    assert chaves(agir(primeiro.andamento, s("pede_visita"), audio=True)) == ["pergunta_periodo"]


@pytest.mark.parametrize("nome", ["nao_entendido", "aceita"])
def test_conversa_travada_pergunta_de_outro_jeito_e_depois_passa(nome):
    primeiro = agir(NO_HORARIO, s(nome))
    assert (chaves(primeiro), primeiro.falas[0].de_novo) == (["pergunta_horario"], True)
    assert agir(primeiro.andamento, s("nao_entendido")).motivo is Motivo.BLOCKED_DRAFT


@pytest.mark.parametrize("nome, valor", [("outro_assunto", ""), ("adia", ""), ("horario", "9h")])
def test_pergunta_adiamento_e_avanco_zeram_a_conta_de_travada(nome, valor):
    travado = replace(NO_HORARIO, sem_avanco=1)
    assert agir(travado, s(nome, valor)).andamento.sem_avanco == 0


# --- do sinal lido à ação -----------------------------------------------------


@pytest.mark.parametrize(
    "andamento, crus, acao",
    [
        # Dúvida entre as opções: o modo não é "afirma", então não é escolha.
        (NO_HORARIO, [("tanto_faz", "", "incerto")], (["pergunta_horario"], None)),
        (NO_HORARIO, [("horario", "9h", "afirma"), ("horario", "11h", "afirma")], (["pergunta_horario"], None)),
        # Todos os oferecidos, um a um, negados: é a recusa dos oferecidos.
        (NO_PLANTAO, [("plantao", p, "nega") for p in DOIS], (["pergunta_outros_plantoes"], None)),
    ],
)
def test_escolha_vem_da_estrutura_do_sinal(andamento, crus, acao):
    from app.leitura import _sem_conflito

    feita = agir(andamento, *_sem_conflito([s(n, v, m) for n, v, m in crus], andamento))
    assert (chaves(feita), feita.motivo) == acao
