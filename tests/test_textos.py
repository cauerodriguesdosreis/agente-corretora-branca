"""Falas da decisão viram balões (app/textos.py) com os textos de textos.md e os dados das planilhas."""

from dataclasses import replace
from datetime import datetime

import pytest

from app import andamento as e
from app.andamento import Andamento
from app.decisao import PERGUNTAS, REDACAO, Fala, decidir
from app.guardrails import SAO_PAULO, check_outbound
from app.leitura import SINAIS, RECUSOU
from app.prompts import ARQUIVO_TEXTOS, ler_textos, textos
from app.textos import montar
from tests.test_decisao import AGENDA, CLT, DOIS, EXPLICADO, NO_HORARIO, NO_PERIODO, NO_PLANTAO, NOS_OUTROS, agir, s

MOMENTO = datetime(2027, 1, 5, 10, tzinfo=SAO_PAULO)


def dizer(decisao, **extras):
    return montar(decisao.falas, AGENDA, momento=MOMENTO, escrito=["(da IA)"], **extras)


def test_pergunta_sozinha_ganha_acolhida_e_junto_de_resposta_nao():
    renda = replace(EXPLICADO, etapa=e.RENDA)
    assert dizer(agir(renda, s("composicao", "individual"), ficha={})) == [
        "Perfeito! Você trabalha registrado ou é autônomo?"
    ]
    assert dizer(agir(NO_PERIODO, s("pergunta_robo")))[-1] == "Fica melhor pra você de manhã, à tarde ou à noite?"


def test_horario_e_plantao_com_o_endereco_da_planilha():
    assert dizer(agir(NO_PERIODO, s("periodo", "manha"))) == [
        "Perfeito! Tenho quarta-feira, 06/01, às 9h ou às 11h. Qual horário fica melhor pra você?"
    ]
    pergunta, locais = dizer(agir(NO_HORARIO, s("tanto_faz")))
    assert pergunta == "Perfeito! Quarta-feira, 06/01, às 9h então! Qual desses plantões fica melhor pra você?"
    assert locais.splitlines() == [f"{p}: {AGENDA.endereco(p)}" for p in DOIS]


def test_um_plantao_so_vai_no_singular():
    assert "Tem também esse, fica" in dizer(agir(NO_PLANTAO, s("plantao", DOIS[0], modo="nega")))[0]


def test_lista_de_documentos_inteira_num_balao_e_a_pergunta_no_fim():
    casal = {**CLT, "composicao_renda": "composta", "vinculo_outra_pessoa": "autonomo"}
    lista, fechamento = dizer(agir(EXPLICADO, s("escolhe_analise"), ficha=casal))
    assert lista.splitlines()[0] == "Maravilha! Vou te passar o que é necessário:"
    assert "Dois últimos holerites" in lista and lista.count("RG/CPF ou CNH") == 1
    assert fechamento == "Consegue me mandar por aqui mesmo?"


@pytest.mark.parametrize(
    "lugar, texto",
    [
        ("Interlagos", "Temos sim! Em Interlagos tem opção de 1 e 2 dormitórios 😊"),
        ("zona sul", "Temos sim! Tem opção em Campo Limpo, "),
        ("Tatuapé", "Nesse lugar não temos lançamento agora, mas temos em Campo Limpo, "),
        ("", "Temos sim! Em Avenida Guido Caloi tem opção de 1 e 2 dormitórios 😊"),
    ],
)
def test_regiao_vem_da_planilha(lugar, texto):
    assert montar([Fala("regiao", {"lugar": lugar})], AGENDA)[0].startswith(texto)


def test_resposta_tem_no_maximo_um_emoji():
    baloes = dizer(agir(EXPLICADO, s("pergunta_robo"), s("pergunta_regiao", "Interlagos")))
    assert "".join(baloes).count("😊") == 1


def test_abertura_leva_o_nome_e_a_saudacao():
    assert dizer(agir(Andamento(), s("aceita"), ficha={}), nome="Ana")[0] == "Olá Ana, bom dia!"


# Todo par de etapa e sinal, para achar bloco sem texto, chave sobrando e pergunta dupla.
ANDAMENTOS = [
    Andamento(), Andamento(e.ABERTURA), Andamento(e.CONTATO), replace(EXPLICADO, etapa=e.RENDA),
    replace(EXPLICADO, etapa=e.VINCULO), EXPLICADO, replace(EXPLICADO, etapa=e.DOCUMENTOS, quer="analise"),
    NO_PERIODO, NO_HORARIO, NO_PLANTAO, NOS_OUTROS, replace(NO_PERIODO, etapa=e.V_PREFERENCIA),
    replace(NOS_OUTROS, etapa=e.V_PREFERENCIA), Andamento(e.ENCERRADA, etapa_anterior=e.CAMINHO),
    replace(EXPLICADO, recusou_visita=True), replace(EXPLICADO, recusou_analise=True),
]  # fmt: skip
VALORES = {
    "periodo": "tarde", "dia": "quinta", "horario": "9h", "plantao": DOIS[0], "preferencia": "17h",
    "mudou_de_ideia": "horario", "composicao": "composta", "vinculo": "autonomo", "renda": "2000.00",
    "regiao_atual": "Grajaú", "regiao_interesse": "Interlagos", "contato_anterior": "ja_visitou", "motivo_contato": "parei",
}  # fmt: skip


@pytest.mark.parametrize("andamento", ANDAMENTOS, ids=lambda a: a.etapa)
@pytest.mark.parametrize("ficha", [{}, CLT], ids=["sem_ficha", "clt"])
def test_toda_combinacao_vira_texto_que_pode_sair(andamento, ficha):
    pares = [(s(n, VALORES.get(n, ""), m),) for n in SINAIS for m in ("afirma", "nega", "pergunta")]
    pares += [(s("horario", RECUSOU),), (s("plantao", RECUSOU),)]
    pares += [(s(p), s(n, VALORES.get(n, ""))) for p in PERGUNTAS for n in SINAIS]
    for sinais in pares:
        feita = decidir(sinais, andamento, ficha, AGENDA)
        baloes = dizer(feita)
        perguntas = [
            f.chave
            for f in feita.falas
            if f.dados.get("com_pergunta")
            or f.chave == "convite_visita"
            or (f.chave.startswith("pergunta_") and f.chave not in ("pergunta_robo", "pergunta_endereco"))
        ]
        assert len(perguntas) <= 1, (andamento.etapa, sinais, perguntas)
        assert all(b.strip() for b in baloes) and "{" not in "".join(baloes)
        assert all(check_outbound(b).allowed for b in baloes)
        assert bool(baloes) or feita.motivo or andamento.etapa == e.ENCERRADA


# --- textos.md ----------------------------------------------------------------


def test_textos_md_e_valido():
    assert textos()["acolhida"] == ["Perfeito!"]


@pytest.mark.parametrize(
    "de, para, erro",
    [
        ("# despedida", "# despedido", "desconhecido"),
        ("# despedida", "# valor_1", "repetido"),
        ("{outro}", "{otro}", "pergunta_horario usa"),
        ("Pode me escrever?", "Seu crédito vai ser aprovado.", "quebra a trava"),
    ],
)
def test_textos_md_errado_derruba_a_subida(de, para, erro):
    texto = ARQUIVO_TEXTOS.read_text(encoding="utf-8")
    with pytest.raises(RuntimeError, match=erro):
        ler_textos(texto.replace(de, para, 1))


def test_bloco_faltando_derruba():
    with pytest.raises(RuntimeError, match="falta o bloco: despedida"):
        ler_textos(ARQUIVO_TEXTOS.read_text(encoding="utf-8").split("# despedida")[0])
    assert REDACAO not in textos()
