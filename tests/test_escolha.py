"""O que o código lê da conversa: o que foi oferecido e o que o lead escolheu da visita."""

from datetime import date, datetime

import pytest

from app import ferramentas
from app.escolha import dias_citados
from app.guardrails import SAO_PAULO

SEGUNDA = date(2026, 12, 28)
GUARAPIRANGA = "Guarapiranga: Rua José Rafaeli, 100, Socorro, São Paulo - SP, CEP 04763-280"
GUIDO = "Guido Caloi: Av. Guido Caloi, 1002, Jardim São Luís (Santo Amaro), São Paulo - SP, CEP 05802-140"
PEDIU = [("lead", "quero visitar"), ("agente", "Fica melhor de manhã, à tarde ou à noite?"), ("lead", "de noite")]
HORARIOS = ("agente", "Perfeito! Tenho segunda-feira, 28/12, às 19h ou às 19h30. Qual horário fica melhor?")
LOCAIS = ("agente", f"19h então! Qual desses plantões fica melhor pra você?\n\n{GUARAPIRANGA}\n{GUIDO}")
# Teste real: horários e plantões na mesma resposta, perguntando só do plantão.
TUDO_JUNTO = ("agente", f"Tenho segunda-feira, 28/12, às 19h ou às 19h30.\n\n{GUARAPIRANGA}\n{GUIDO}\n\nQual plantão fica melhor?")
ATE_O_HORARIO = [*PEDIU, HORARIOS]
ATE_O_LOCAL = [*ATE_O_HORARIO, ("lead", "19h"), LOCAIS]


@pytest.fixture(autouse=True)
def domingo_27_12(monkeypatch):
    monkeypatch.setattr(ferramentas, "agora", lambda: datetime(2026, 12, 27, 10, tzinfo=SAO_PAULO))


def ler(falas, *novas):
    return ferramentas.escolha_da_visita(falas, novas)


@pytest.mark.parametrize(
    "texto, horario",
    [
        ("19h", "19h"),
        ("19", "19h"),
        ("às 19", "19h"),
        ("7 da noite", "19h"),
        ("sete da noite", "19h"),
        ("7 e meia", "19h30"),
        ("19:30", "19h30"),
        ("o primeiro", "19h"),
        ("o segundo", "19h30"),
        ("o segundo horário", "19h30"),
        ("tanto faz", "19h"),
        ("pode ser às 19h?", "19h"),
        ("19h não dá, prefiro 19h30", "19h30"),
        # Não é escolha.
        ("19h ou 19h30?", None),
        ("depois das 19h", None),
        ("trabalho até as 19h", None),
        ("não consigo às 19h", None),
        ("nenhum desses dá", None),
        ("sim", None),
        ("1", None),
        ("quanto custa?", None),
    ],
)
def test_horario_que_o_lead_escolheu(texto, horario):
    escolha = ler(ATE_O_HORARIO, texto)
    assert (escolha.horario, escolha.local) == (horario, None)
    assert escolha.dias == (SEGUNDA,)


@pytest.mark.parametrize(
    "texto, local",
    [
        ("no de Guarapiranga", "Guarapiranga"),
        ("no guido", "Guido Caloi"),
        ("o primeiro", "Guarapiranga"),
        ("o segundo", "Guido Caloi"),
        ("tanto faz", "Guarapiranga"),
        ("Guarapiranga não, Guido Caloi", "Guido Caloi"),
        # Pedido pelo nome vale mesmo fora dos oferecidos.
        ("quero o de Interlagos", "Interlagos"),
        # Não é escolha.
        ("sim", None),
        ("moro em Interlagos", None),
        ("onde fica o de Interlagos?", None),
        ("Guarapiranga ou Guido Caloi?", None),
        ("os dois ficam longe pra mim", None),
    ],
)
def test_local_que_o_lead_escolheu(texto, local):
    escolha = ler(ATE_O_LOCAL, texto)
    assert (escolha.horario, escolha.local) == ("19h", local)


def test_horario_e_plantao_juntos_so_o_horario_foi_escolhido():
    escolha = ler([*PEDIU, TUDO_JUNTO], "19h")
    assert (escolha.horario, escolha.local) == ("19h", None)
    # "O primeiro" responde à pergunta feita, que foi a do plantão.
    assert (ler([*PEDIU, TUDO_JUNTO], "o primeiro").horario, ler([*PEDIU, TUDO_JUNTO], "o primeiro").local) == (
        None,
        "Guarapiranga",
    )


def test_recusa_dos_oferecidos_e_de_um_so():
    assert ler(ATE_O_LOCAL, "os dois ficam longe pra mim").recusados == {"Guarapiranga", "Guido Caloi"}
    assert ler(ATE_O_LOCAL, "Guarapiranga é longe").recusados == {"Guarapiranga"}
    assert ler(ATE_O_HORARIO, "nenhum desses dá").recusados == frozenset()


def test_nome_de_regiao_ou_do_lancamento_nao_e_plantao():
    regioes = ("agente", "Temos em Interlagos e em Campo Limpo! Você já visitou ou é o primeiro contato?")
    assert ler([regioes], "gostei de Interlagos").local is None
    assert ler([("agente", "Temos na Guido Caloi")], "vi o anúncio da Guido Caloi").local is None
    assert ler([], "quero visitar o plantão de Interlagos").local == "Interlagos"


def test_mudar_de_periodo_ou_de_dia_reabre_a_escolha():
    escolha = ler([*ATE_O_HORARIO, ("lead", "19h")], "aliás, prefiro de manhã")
    assert (escolha.horario, escolha.dias) == (None, ())
    escolha = ler(ATE_O_HORARIO, "terça às 19h")
    assert (escolha.horario, escolha.dias) == ("19h", ())


def test_dia_que_ja_passou_nao_vale():
    passado = ("agente", "Tenho segunda-feira, 21/12, às 19h ou às 19h30. Qual horário fica melhor?")
    escolha = ler([*PEDIU, passado], "19h")
    assert (escolha.horario, escolha.dias) == ("19h", ())


def test_dias_citados():
    hoje = date(2026, 12, 27)
    assert dias_citados("Segunda-feira, 28/12", hoje) == (SEGUNDA,)
    assert dias_citados("segunda", hoje) == (SEGUNDA,)
    assert dias_citados("segunda, 04/01", hoje) == (date(2027, 1, 4),)
    assert dias_citados("de segunda a sexta", hoje) == ()
    assert dias_citados("a segunda opção", hoje) == ()
    assert dias_citados("dia 45/13", hoje) == ()


# --- o que consultar_horarios_plantao entrega em cada etapa ---------------------


def consultar(falas, *novas, **argumentos):
    return ferramentas.consultar_horarios_plantao(**{"periodo": "noite", **argumentos}, visita=ler(falas, *novas))


def nomes(locais):
    return [l["local"] for l in locais]


def test_etapa_do_horario_sem_nenhum_plantao():
    resultado = consultar(PEDIU[:-1], "de noite")
    assert set(resultado) == {"encontrou", "dia", "horarios", "proximo_passo"}
    assert (resultado["dia"], resultado["horarios"]) == ("segunda-feira, 28/12", ["19h", "19h30"])


@pytest.mark.parametrize("oferta", [HORARIOS, TUDO_JUNTO])
def test_etapa_do_local_so_com_os_prioritarios(oferta):
    resultado = consultar([*PEDIU, oferta], "19h")
    assert set(resultado) == {"encontrou", "dia", "horario", "locais_prioritarios", "proximo_passo"}
    assert (resultado["dia"], resultado["horario"]) == ("segunda-feira, 28/12", "19h")
    assert nomes(resultado["locais_prioritarios"]) == ["Guarapiranga", "Guido Caloi"]


def test_prioritarios_recusados_trazem_os_outros():
    resultado = consultar(ATE_O_LOCAL, "os dois ficam longe pra mim")
    assert nomes(resultado["outros_locais"]) == ["Campo Limpo", "Interlagos"]
    assert "locais_prioritarios" not in resultado
    # Recusado só um, o outro prioritário continua na mesa.
    assert nomes(consultar(ATE_O_LOCAL, "Guarapiranga é longe")["locais_prioritarios"]) == ["Guido Caloi"]


def test_todos_recusados_pergunta_a_regiao():
    outros = ("agente", "Tem também o plantão de Campo Limpo e o plantão de Interlagos. Qual plantão fica melhor?")
    resultado = consultar([*ATE_O_LOCAL, ("lead", "os dois ficam longe"), outros], "nenhum desses serve")
    assert "locais_prioritarios" not in resultado and "outros_locais" not in resultado
    assert "qual região" in resultado["proximo_passo"]


def test_onde_fica_traz_os_prioritarios_sem_horario():
    resultado = consultar([], "onde fica o plantão?")
    assert set(resultado) == {"encontrou", "locais_prioritarios", "proximo_passo"}


def test_plantao_pedido_pelo_nome_vem_sozinho():
    resultado = consultar([], "onde fica o plantão de Interlagos?")
    assert nomes(resultado["plantao_pedido"]) == ["Interlagos"]
    assert "locais_prioritarios" not in resultado
    # Pedido antes do horário: a etapa é a do horário, sem oferecer outro plantão.
    resultado = consultar([("lead", "quero visitar o plantão de Interlagos"), PEDIU[1]], "de noite")
    assert resultado["horarios"] == ["19h", "19h30"] and "Interlagos" in resultado["proximo_passo"]


def test_tudo_escolhido_manda_passar_e_dia_vencido_manda_confirmar():
    resultado = consultar(ATE_O_LOCAL, "Interlagos")
    assert resultado["local"] == "Interlagos" and "passar_para_corretora" in resultado["proximo_passo"]
    vencido = [(a, t.replace("28/12", "21/12")) for a, t in ATE_O_LOCAL]
    resultado = consultar(vencido, "Interlagos")
    assert resultado["dia"] == "segunda-feira, 28/12" and "pode ser nesse dia" in resultado["proximo_passo"]
