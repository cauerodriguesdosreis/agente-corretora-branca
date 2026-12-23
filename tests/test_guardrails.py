from datetime import datetime, timezone

import pytest

from app.guardrails import (
    SAO_PAULO,
    HandoffReason,
    check_inbound,
    check_outbound,
    within_service_hours,
)

# --- Rule 1: only the hard locks of document 04 block ---------------------


@pytest.mark.parametrize(
    "reply, rule",
    [
        # Lock 1: final price, discount or payment term with a number.
        ("O apartamento sai por R$ 230.000", "currency_amount"),
        ("230 000 de financiamento", "currency_amount"),
        ("Fica em torno de 250 mil", "amount_in_words"),
        ("Fica uns duzentos mil", "amount_in_words"),
        ("O valor do apartamento fica em 230", "price_amount"),
        ("Tem 10% de desconto", "discount"),
        ("A parcela fica em 800 por mês", "installment_amount"),
        ("Dá pra parcelar em 10x", "installment_amount"),
        ("Dá pra começar com entrada de 10%", "down_payment_amount"),
        # Lock 2: promise of credit approval or of what Caixa releases.
        ("Com essa renda você consegue financiar", "financing_promise"),
        ("Dá pra financiar sim!", "financing_promise"),
        ("dá para financiar sim", "financing_promise"),
        ("É possível financiar sim", "financing_promise"),
        ("Você teria direito a um apartamento de 2 quartos", "financing_promise"),
        ("Você ganha subsídio do governo", "financing_promise"),
        ("Seu crédito vai ser aprovado", "approval_promise"),
        ("Seu crédito aprovado sai rapidinho", "approval_promise"),
        ("A Caixa vai aprovar seu financiamento", "approval_promise"),
        # "se" longe do verbo não é pergunta: continua promessa.
        ("Se você quiser, o crédito vai ser aprovado", "approval_promise"),
        ("A Caixa libera até 200 mil", "amount_in_words"),
        ("A Caixa libera o financiamento pra você", "caixa_release"),
        # Lock 3: construction delivery date.
        ("A entrega das chaves é em março de 2028", "delivery_date"),
        ("O apartamento fica pronto em dezembro de 2027", "delivery_date"),
        # Lock 4: contractual expectation.
        ("Posso te mandar a tabela de preços", "price_table"),
    ],
)
def test_blocks_hard_locks(reply, rule):
    result = check_outbound(reply)
    assert result.allowed is False
    assert result.rule == rule


@pytest.mark.parametrize(
    "reply",
    [
        # Step 1: the agent answers price questions without numbers or promises.
        "O valor depende do que a Caixa aprova pro seu perfil, por isso o primeiro passo é a análise.",
        "Os valores a corretora te passa na visita.",
        "O FGTS pode entrar como parte da entrada.",
        "A entrada pode ser parcelada durante a obra.",
        "A parcela depende do que a Caixa aprova pro seu perfil.",
        "O quanto a Caixa libera depende da análise de crédito.",
        "A análise mostra quanto você consegue financiar.",
        "a análise mostra se dá pra financiar",
        "pra saber se dá pra financiar, o primeiro passo é a análise",
        "Pra saber se é possível financiar, o primeiro passo é a análise.",
        # "se" (ou "quanto") antes da aprovação é pergunta que a análise responde.
        "Pra saber se o crédito vai ser aprovado, o primeiro passo é a análise.",
        "Pra saber se o crédito sai aprovado, o primeiro passo é a análise.",
        "A análise mostra se você vai ser aprovado.",
        "A análise mostra se a Caixa vai aprovar.",
    ],
)
def test_allows_step_one_replies(reply):
    assert check_outbound(reply).allowed is True


@pytest.mark.parametrize(
    "reply",
    [
        "Oie! Tudo bem? 😊",
        "Maravilha! Qual região você prefere?",
        "Posso agendar sua visita no plantão da Guido Caloi amanhã?",
        "Para a análise de crédito, a corretora vai precisar de alguns documentos.",
        "A entrada do plantão fica do lado da estação.",
        "Te espero na entrada do plantão às 10h.",
        "Mil desculpas pela demora!",
        "RG/CPF, 2 holerites",
        "Dá pra fazer a análise sim 😊",
        # Resposta sobre mandar documento: "consegue sim" e "dá certo" não são promessa de crédito.
        "Consegue sim, pode mandar por aqui mesmo!",
        "Dá certo sim, manda a foto por aqui.",
    ],
)
def test_allows_normal_replies(reply):
    assert check_outbound(reply).allowed is True


# --- Rule 2: hand-off to the broker ---------------------------------------


@pytest.mark.parametrize(
    "message, reason",
    [
        ("Meu nome tá sujo, ainda consigo?", HandoffReason.NAME_RESTRICTION),
        ("Tenho uma restrição no Serasa", HandoffReason.NAME_RESTRICTION),
        ("Tenho uma pendência no banco", HandoffReason.NAME_RESTRICTION),
        ("Tô devendo no cartão", HandoffReason.NAME_RESTRICTION),
        ("Meu CPF tá com problema", HandoffReason.NAME_RESTRICTION),
        ("Meu score é baixo", HandoffReason.NAME_RESTRICTION),
        ("Sou aposentado", HandoffReason.SPECIAL_CASE),
        ("Sou pensionista", HandoffReason.SPECIAL_CASE),
        ("Sou servidor público", HandoffReason.SPECIAL_CASE),
        ("Já tenho um imóvel", HandoffReason.SPECIAL_CASE),
        ("Quero falar com a corretora", HandoffReason.HUMAN_REQUEST),
        ("Posso falar com a Branca?", HandoffReason.HUMAN_REQUEST),
        ("Me passa pra um atendente", HandoffReason.HUMAN_REQUEST),
        ("Chama a corretora pra mim", HandoffReason.HUMAN_REQUEST),
        ("Prefiro conversar com uma pessoa de verdade", HandoffReason.HUMAN_REQUEST),
        ("Segue meus documentos", HandoffReason.DOCUMENTS),
        ("Já mandei o RG e o holerite", HandoffReason.DOCUMENTS),
        ("mandei meus documentos", HandoffReason.DOCUMENTS),
        # Para outro corretor e, na mesma mensagem, para nós: passa.
        ("Já mandei pra outro corretor, mas segue o RG", HandoffReason.DOCUMENTS),
    ],
)
def test_hands_off_to_broker(message, reason):
    assert check_inbound(message) == reason


@pytest.mark.parametrize(
    "message",
    [
        "Não tenho restrição",
        "Não possuo restrição",
        "Não tenho nome sujo",
        "Não tenho nenhuma restrição",
        "Não possuo nome sujo",
        "Estou sem restrição",
        "Nenhuma restrição",
        "Não tenho dívida nem restrição",
        "Não tenho nenhum tipo de restrição no nome",
        "Não tenho restrição no SPC nem no Serasa",
    ],
)
def test_denied_restriction_stays_with_the_agent(message):
    assert check_inbound(message) is None


@pytest.mark.parametrize(
    "message",
    [
        "Possuo restrição",
        "Possuo nome sujo",
        "Tenho restrição no Serasa",
        # Denies one thing and admits another.
        "Não tenho restrição, mas tô devendo no cartão",
        "Não tenho nome sujo, mas meu score é baixo",
        "Não tenho nome limpo, possuo restrição",
        "Não sei se tenho restrição",
    ],
)
def test_admitted_restriction_still_hands_off(message):
    assert check_inbound(message) is HandoffReason.NAME_RESTRICTION


def test_attachment_always_hands_off():
    assert check_inbound("", has_attachment=True) == HandoffReason.DOCUMENTS


@pytest.mark.parametrize(
    "message",
    [
        "Oi, vi o anúncio do apartamento",
        "Quais documentos eu preciso?",
        "Moro na zona sul, perto de Interlagos",
        "Trabalho registrado há 3 anos",
        "Não tenho dívida nenhuma",
        "Não sou autônomo",
        "Quero sair do aluguel",
        "Não tenho imóvel no meu nome ainda",
        "Não tô devendo nada",
        "Vou de uber até o plantão",
        "Você é robô?",
        "Quero juntar renda com outra pessoa",
        "Quero visitar a corretora de manhã",
        "Moro com uma pessoa só",
        "Não precisa chamar a corretora",
    ],
)
def test_agent_keeps_the_conversation(message):
    assert check_inbound(message) is None


@pytest.mark.parametrize(
    "message",
    [
        "Sou autônomo, trabalho por conta",
        "Trabalho sem registro",
        "Tenho um negócio próprio sem MEI",
        "Trabalho por conta própria",
        "Sou uber",
        "Sou motorista de aplicativo",
        "Faço uns bicos",
        "Sou diarista",
        "Sou freelancer",
        "Tenho um negócio próprio",
        "Comprovo renda pelo imposto de renda",
        "Declaro imposto de renda todo ano",
    ],
)
def test_self_employed_stays_with_the_agent(message):
    # The agent asks for the documents; sending them is what hands off.
    assert check_inbound(message) is None


@pytest.mark.parametrize(
    "message",
    [
        "Sou MEI",
        "sou mei, consigo financiar?",
        "Tenho MEI faz dois anos",
        "Tenho CNPJ",
        "Tenho um CNPJ no meu nome",
        "Tenho um negócio próprio com CNPJ",
        "Sou microempreendedora individual",
        "Sou micro empreendedor",
        "Meu marido é MEI",
        "Vocês aceitam MEI?",
        "Sou autônomo, tenho MEI",
        "MEI",
        # The negation is about something else.
        "Não, sou MEI",
        "Não sou registrado, sou MEI",
        "Trabalho sem carteira, tenho CNPJ",
    ],
)
def test_mei_hands_off(message):
    assert check_inbound(message) is HandoffReason.MEI


@pytest.mark.parametrize(
    "message",
    [
        "Não sou MEI",
        "Não tenho MEI",
        "Não tenho CNPJ",
        "Não sou mais MEI",
        "Não tenho MEI nem CNPJ",
        "Não tenho CNPJ ou MEI",
        "Nunca fui MEI",
        "Sou autônomo, mas não sou MEI",
        "Sou autônoma sem CNPJ",
        "Não sou microempreendedor individual",
        # Not about the client's income.
        "Qual o CNPJ de vocês?",
        "Vocês têm CNPJ?",
        "Tô mei perdida nisso",
        "Posso ir mei dia?",
        "Ganho um salário e meio",
    ],
)
def test_no_mei_stays_with_the_agent(message):
    assert check_inbound(message) is None


def test_denied_mei_does_not_hide_another_reason():
    assert check_inbound("Não sou MEI, sou aposentado") is HandoffReason.SPECIAL_CASE
    assert check_inbound("Sou MEI e tô com nome sujo") is HandoffReason.NAME_RESTRICTION


def test_self_employed_sending_documents_hands_off():
    assert check_inbound("Sou autônomo, segue meus extratos") is HandoffReason.DOCUMENTS


# --- Rule 3: service hours (06:00 to 21:00, Sao Paulo) --------------------


@pytest.mark.parametrize(
    "hour, minute, expected",
    [
        (5, 59, False),
        (6, 0, True),
        (14, 30, True),
        (20, 59, True),
        (21, 0, False),
        (23, 15, False),
    ],
)
def test_service_hours(hour, minute, expected):
    moment = datetime(2026, 12, 8, hour, minute, tzinfo=SAO_PAULO)
    assert within_service_hours(moment) is expected


def test_service_hours_converts_from_utc():
    # 09:30 UTC is 06:30 in Sao Paulo (UTC-3).
    assert within_service_hours(datetime(2026, 12, 8, 9, 30, tzinfo=timezone.utc)) is True


def test_service_hours_rejects_naive_datetime():
    with pytest.raises(ValueError):
        within_service_hours(datetime(2026, 12, 8, 10, 0))


@pytest.mark.parametrize(
    "message",
    [
        "já mandei meus documentos pra outro corretor",
        "Já enviei os documentos para outra imobiliária e não deu em nada",
        "mandei o holerite pra uma outra corretora ano passado",
    ],
)
def test_documents_sent_to_someone_else_stay_with_the_agent(message):
    # A previous contact, not documents sent to us.
    assert check_inbound(message) is None



# Answering question 1, documents told in the past tense are a previous contact.
@pytest.mark.parametrize(
    "message",
    [
        "já enviei meus documentos em outra imobiliária",
        "ja mandei os documentos pro corretor antigo",
        "enviei os documentos na outra vez e reprovou",
        "entreguei meu rg e holerite lá ano passado",
    ],
)
def test_documents_in_the_past_answering_question_1_stay_with_the_agent(message):
    assert check_inbound(message, answering_question_1=True) is None


@pytest.mark.parametrize(
    "message",
    ["segue meus documentos", "seguem o rg e o holerite", "estou mandando meus documentos agora"],
)
def test_documents_sent_now_answering_question_1_still_hand_off(message):
    assert check_inbound(message, answering_question_1=True) is HandoffReason.DOCUMENTS


def test_attachment_answering_question_1_still_hands_off():
    assert check_inbound("", has_attachment=True, answering_question_1=True) is HandoffReason.DOCUMENTS


@pytest.mark.parametrize("message", ["mandei meus documentos", "enviei os documentos na outra vez e reprovou"])
def test_documents_in_the_past_outside_question_1_still_hand_off(message):
    assert check_inbound(message) is HandoffReason.DOCUMENTS
