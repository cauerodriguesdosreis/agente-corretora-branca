"""Conferência da leitura (app/leitura.py) com a IA trocada: o que o código aceita, recusa e descarta."""

import json
from datetime import date, datetime
from types import SimpleNamespace

import httpx2
import openai
import pytest

from app import leitura
from app.andamento import ETAPAS, Andamento
from app.guardrails import SAO_PAULO, HandoffReason
from app.leitura import FERRAMENTA, SINAIS, LeituraInvalida, ler
from app.llm import LimiteDoProvedor, RespostaIncompleta
from app.prompts import prompt_da_leitura
from app.regras import PASSAGENS, motivo_da_passagem

AGORA = datetime(2027, 1, 5, 10, tzinfo=SAO_PAULO)
PLANTOES = ["Guarapiranga", "Guido Caloi", "Campo Limpo", "Interlagos"]
NO_HORARIO = Andamento("v_horario", dia=date(2027, 1, 6), horarios_oferecidos=("9h", "11h"))
NO_PLANTAO = Andamento("v_plantao", horario="9h", plantoes_oferecidos=("Guarapiranga", "Guido Caloi"))


def bruto(sinal, trecho, valor="", modo="afirma", de_quem="lead"):
    return {"sinal": sinal, "trecho": trecho, "valor": valor, "modo": modo, "de_quem": de_quem}


class IA:
    """Uma resposta por chamada: lista de sinais, texto cru dos argumentos, None (sem ferramenta) ou erro."""

    def __init__(self, *respostas):
        self.respostas = list(respostas)
        self.pedidos = []

    def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None, *, max_tokens, temperatura, esforco):
        assert (ferramentas, escolha_ferramenta) == ([FERRAMENTA], "required")
        self.pedidos.append(mensagens)
        resposta = self.respostas.pop(0)
        if isinstance(resposta, Exception):
            raise resposta
        if resposta is None:
            return SimpleNamespace(content="oi", tool_calls=None)
        argumentos = resposta if isinstance(resposta, str) else json.dumps({"sinais": resposta})
        return SimpleNamespace(tool_calls=[SimpleNamespace(function=SimpleNamespace(arguments=argumentos))])


def ler_com(ia, *mensagens, andamento=Andamento("renda"), fala="Só no seu nome?"):
    return ler(ia, mensagens, fala, andamento, PLANTOES, AGORA)


def lidos(leitura_feita):
    return [(s.nome, s.valor) for s in leitura_feita.sinais]


def test_sinal_que_confere_sai_na_primeira_leitura():
    ia = IA([bruto("composicao", "so eu", "individual")])

    feita = ler_com(ia, "Só   EU!")

    assert lidos(feita) == [("composicao", "individual")]
    assert (feita.chamadas, feita.descartados) == (1, 0)


def test_pedido_leva_a_ultima_fala_as_ofertas_e_as_mensagens():
    ia = IA([bruto("horario", "o primeiro", "9h")])

    ler_com(ia, "o primeiro", "obrigado", andamento=NO_HORARIO, fala="Qual fica melhor?")

    sistema, usuario = (m["content"] for m in ia.pedidos[0])
    assert sistema == prompt_da_leitura()
    for parte in ("Qual fica melhor?", "9h, 11h", "quarta, 06/01", "Hoje: terca, 05/01/2027", "Interlagos",
                  "<mensagem>o primeiro</mensagem>", "<mensagem>obrigado</mensagem>"):  # fmt: skip
        assert parte in usuario


def test_cpf_nao_vai_para_a_ia():
    ia = IA([bruto("documentos", "meu cpf")])

    ler_com(ia, "meu cpf 529.982.247-25")

    assert "529" not in json.dumps(ia.pedidos)


def test_trecho_inventado_ganha_nova_leitura_e_depois_e_descartado():
    errado = [bruto("composicao", "vou sozinho", "individual")]
    ia = IA(errado, errado)

    feita = ler_com(ia, "oi")

    assert lidos(feita) == [("nao_entendido", "")]
    assert (feita.chamadas, feita.descartados) == (2, 1)
    assert "copie letra por letra" in ia.pedidos[1][-1]["content"]


def test_segunda_leitura_corrige_a_primeira():
    ia = IA([bruto("horario", "as nove", "10h")], [bruto("horario", "as nove", "9h")])

    assert lidos(ler_com(ia, "as nove", andamento=NO_HORARIO)) == [("horario", "9h")]


def test_passar_repetido_nas_duas_leituras_vale_mesmo_sem_o_trecho():
    errado = [bruto("restricao", "nome sujo")]

    feita = ler_com(IA(errado, errado), "to enrolado no serasa")

    assert lidos(feita) == [("restricao", "")] and feita.descartados == 0


def test_passar_que_nao_se_repete_e_descartado():
    ia = IA([bruto("mei", "tenho mei")], [bruto("vinculo", "conta propria", "autonomo")])

    assert lidos(ler_com(ia, "trabalho por conta propria")) == [("vinculo", "autonomo")]


def test_negado_na_primeira_nao_confirma_o_passar_da_segunda():
    ia = IA([bruto("mei", "sem mei", modo="nega")], [bruto("mei", "tem mei")])

    assert lidos(ler_com(ia, "oi")) == [("nao_entendido", "")]


def test_passar_ja_conferido_nao_se_perde_na_segunda_leitura():
    ia = IA([bruto("mei", "sou mei"), bruto("renda", "3 mil", "muito")], [bruto("renda", "3 mil", "3.000")])

    assert lidos(ler_com(ia, "sou mei, tiro 3 mil")) == [("mei", ""), ("renda", "3000.00")]


@pytest.mark.parametrize(
    "andamento, sinal, valor, aceito",
    [
        (NO_HORARIO, "horario", "9H", "9h"),
        (NO_HORARIO, "horario", "recusou", "recusou"),
        (NO_HORARIO, "horario", "17h", None),
        (Andamento("renda"), "horario", "9h", None),
        (Andamento("renda"), "horario", "recusou", None),
        (NO_PLANTAO, "plantao", "guarapiranga", "Guarapiranga"),
        # Existe, embora não oferecido: vale pelo nome.
        (NO_PLANTAO, "plantao", "Interlagos", "Interlagos"),
        (NO_PLANTAO, "plantao", "Tatuapé", None),
        (NO_PLANTAO, "plantao", "recusou", "recusou"),
        (Andamento("renda"), "plantao", "recusou", None),
        (Andamento("v_periodo"), "periodo", "madrugada", None),
        (Andamento("v_periodo"), "dia", "sábado", "sabado"),
        (Andamento("v_periodo"), "dia", "15/01", "15/01"),
        (Andamento("v_periodo"), "dia", "31/02", None),
        (Andamento("vinculo"), "renda", "2.500", "2500.00"),
        (Andamento("vinculo"), "renda", "2500,50", "2500.50"),
        (Andamento("vinculo"), "renda", "250000", None),
        (Andamento("vinculo"), "renda", "nan", None),
        (Andamento("vinculo"), "vinculo", "", None),
        (Andamento("renda"), "regiao_atual", "tel 11987654321", None),
        (Andamento("renda"), "pergunta_regiao", "", ""),
        (Andamento("renda"), "adia", "depois", ""),
    ],
)
def test_valor_so_se_for_permitido_agora(andamento, sinal, valor, aceito):
    lido, erro = leitura.conferir(bruto(sinal, "isso", valor), ["isso ai"], andamento, PLANTOES)

    assert (erro is None) is (aceito is not None)
    if aceito is not None:
        assert lido.valor == aceito


@pytest.mark.parametrize("nome, valores", [("horario", ("9h", "11h")), ("plantao", ("Guarapiranga", "Guido Caloi"))])
def test_duas_escolhas_ao_mesmo_tempo_nao_sao_escolha(nome, valores):
    andamento = NO_HORARIO if nome == "horario" else NO_PLANTAO
    feita = ler_com(IA([bruto(nome, "tanto um", v) for v in valores]), "tanto um quanto o outro", andamento=andamento)

    assert lidos(feita) == [("nao_entendido", "")]


@pytest.mark.parametrize("sinal, valor", [("horario", "9h"), ("tanto_faz", "")])
def test_escolha_em_duvida_nao_e_escolha(sinal, valor):
    ia = IA([bruto(sinal, "9 ou 11", valor, modo="incerto")])

    assert lidos(ler_com(ia, "9 ou 11", andamento=NO_HORARIO)) == [("nao_entendido", "")]


def test_recusar_um_por_um_todos_os_oferecidos_e_recusar():
    um, outro = (bruto("plantao", "os dois", p, modo="nega") for p in NO_PLANTAO.plantoes_oferecidos)

    assert lidos(ler_com(IA([um, outro]), "os dois", andamento=NO_PLANTAO)) == [("plantao", "recusou")]
    assert lidos(ler_com(IA([um]), "os dois", andamento=NO_PLANTAO)) == [("plantao", "Guarapiranga")]


def test_hora_fora_da_oferta_recusa_os_horarios_oferecidos():
    ia = lambda: IA([bruto("preferencia", "17h", "17h")])

    assert lidos(ler_com(ia(), "17h", andamento=NO_HORARIO)) == [("preferencia", "17h"), ("horario", "recusou")]
    # Fora da pergunta do horário, ou com um horário escolhido, é só a preferência.
    assert lidos(ler_com(ia(), "17h", andamento=NO_PLANTAO)) == [("preferencia", "17h")]
    com_escolha = IA([bruto("horario", "9h", "9h"), bruto("preferencia", "perto do metro", "perto do metrô")])
    assert lidos(ler_com(com_escolha, "9h, perto do metro", andamento=NO_HORARIO))[0] == ("horario", "9h")


def test_nao_entendido_some_se_houver_outro_sinal():
    ia = IA([bruto("nao_entendido", "ata"), bruto("aceita", "👍")])

    assert lidos(ler_com(ia, "ata 👍")) == [("aceita", "")]


@pytest.mark.parametrize("ruim", [None, "{quebrado", '{"sinais": []}', '["x"]', RespostaIncompleta("length")])
def test_sem_chamada_que_de_para_ler_le_de_novo_uma_vez(ruim):
    assert lidos(ler_com(IA(ruim, [bruto("aceita", "sim")]), "sim")) == [("aceita", "")]
    with pytest.raises(LeituraInvalida):
        ler_com(IA(ruim, ruim), "sim")


def test_provedor_que_recusa_a_chamada_malformada_conta_como_leitura_ruim():
    pedido = httpx2.Request("POST", "https://provedor.exemplo/v1")
    recusa = openai.BadRequestError("texto do lead", response=httpx2.Response(400, request=pedido), body=None)

    assert lidos(ler_com(IA(recusa, [bruto("aceita", "sim")]), "sim")) == [("aceita", "")]


def test_limite_do_provedor_sobe_para_quem_chama():
    with pytest.raises(LimiteDoProvedor):
        ler_com(IA(LimiteDoProvedor("limite_de_requisicoes", 429, 2)), "sim")


def test_log_nao_leva_o_texto_do_lead(capsys):
    ler_com(IA([bruto("regiao_atual", "moro no grajau", "Grajaú")]), "moro no grajau")

    log = capsys.readouterr().out
    assert log == "Leitura: sinais=1 chamadas=1 descartados=0\n"


# --- o prompt e os sinais do código não se separam ------------------------------------------


def test_prompt_define_todos_os_sinais_e_nenhum_a_mais():
    definidos = [l[2:].split(":")[0] for l in prompt_da_leitura().splitlines() if l.startswith("- ")]
    campos = {"trecho", "de_quem", "modo", "valor"}

    assert sorted(d for d in definidos if d not in campos) == sorted(SINAIS)


def test_toda_etapa_diz_o_que_o_agente_espera():
    assert set(leitura._O_QUE_A_ETAPA_ESPERA) == set(ETAPAS)


# --- regras de passar (app/regras.py) -------------------------------------------------------


@pytest.mark.parametrize(
    "sinal, modo, de_quem, motivo",
    [
        ("restricao", "passado", "lead", HandoffReason.NAME_RESTRICTION),
        ("restricao", "afirma", "compra_junto", HandoffReason.NAME_RESTRICTION),
        ("restricao", "afirma", "outra_pessoa", None),
        ("tem_imovel", "passado", "lead", HandoffReason.SPECIAL_CASE),
        ("renda_especial", "incerto", "incerto", HandoffReason.SPECIAL_CASE),
        ("mei", "pergunta", "lead", HandoffReason.MEI),
        ("mei", "passado", "lead", None),
        ("documentos", "afirma", "lead", HandoffReason.DOCUMENTS),
        ("documentos", "depois", "lead", None),
        ("documentos", "passado", "lead", None),
        ("irritacao", "afirma", "compra_junto", None),
        ("pergunta_valor", "afirma", "lead", None),
    ],
)
def test_quando_um_sinal_passa(sinal, modo, de_quem, motivo):
    assert motivo_da_passagem(sinal, modo, de_quem) is motivo


@pytest.mark.parametrize("sinal", PASSAGENS)
def test_negado_ou_de_outra_pessoa_nunca_passa(sinal):
    assert motivo_da_passagem(sinal, "nega", "lead") is None
    assert motivo_da_passagem(sinal, "afirma", "outra_pessoa") is None
