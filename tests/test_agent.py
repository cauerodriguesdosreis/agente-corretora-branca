"""Agente com um cliente de IA falso: o que vai para a IA e o que volta dela."""

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.agent import (
    ABERTURA_DA_LISTA,
    APRESENTACAO,
    FECHAMENTO_DA_LISTA,
    MAX_RODADAS_FERRAMENTAS,
    PERGUNTA_DO_PERIODO as ATALHO,
    PREFIXO_CORRETORA,
    descrever,
    explicacao_enviada,
    faz_pergunta_3,
    textos_do_lead_que_contam,
    mensagem_de_sistema,
    montar_lista,
    normalizar_saida,
    precisa_de_abertura,
    primeiro_contato,
    respond,
    separar_baloes,
    tirar_parenteses,
)
from app import ferramentas, roteiro
from app.guardrails import SAO_PAULO, check_outbound
from app.prompts import BOAS_VINDAS
from app.ferramentas import FERRAMENTAS, consultar_documentos
from app.guardrails import HandoffReason
from app.prompts import ponte, prompt_do_sistema


def texto(conteudo):
    """Uma message do SDK só com texto."""
    return SimpleNamespace(content=conteudo, tool_calls=None)


def pede(*chamadas, conteudo=None):
    """Uma message do SDK pedindo ferramentas: chamadas são (id, nome, argumentos)."""
    return SimpleNamespace(
        content=conteudo,
        tool_calls=[
            SimpleNamespace(id=id_, type="function", function=SimpleNamespace(name=nome, arguments=argumentos))
            for id_, nome, argumentos in chamadas
        ],
        # Campo extra do SDK, que não pode voltar para o provedor.
        refusal=None,
    )


class IAFalsa:
    """Devolve as respostas em ordem; a última se repete."""

    def __init__(self, *respostas):
        self.respostas = [texto(r) if isinstance(r, str) else r for r in (respostas or ("Oie! Tudo bem? 😊",))]
        self.chamadas = []
        self.escolhas = []

    def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
        # Cópia: o agente acrescenta mensagens à mesma lista entre as rodadas.
        self.chamadas.append([dict(m) for m in mensagens])
        self.escolhas.append(escolha_ferramenta)
        assert ferramentas == FERRAMENTAS
        return self.respostas[min(len(self.chamadas), len(self.respostas)) - 1]

    def completar(self, mensagens):
        return self.chamar(mensagens).content


@dataclass(frozen=True)
class Registro:
    autor: str
    texto: str | None
    tipo: str = "text"


# O agente já falou: sem o balão da apresentação, que tem testes próprios.
JA_CONVERSANDO = [Registro("lead", "Oi"), Registro("agente", "Oie! Aqui é o Cauê")]


def test_chat_tem_prompt_historico_e_mensagens_novas():
    ia = IAFalsa()
    historico = [
        Registro("lead", "Oi"),
        Registro("agente", "Oie! Aqui é o Cauê"),
        Registro("corretora", "Oi, sou a Branca"),
        Registro("lead", None, tipo="audio"),
    ]

    respond(["Quanto custa?", "É em Interlagos?"], history=historico, llm=ia)

    (chat,) = ia.chamadas
    assert chat == [
        {"role": "system", "content": mensagem_de_sistema()},
        {"role": "user", "content": "Oi"},
        {"role": "assistant", "content": "Oie! Aqui é o Cauê"},
        {"role": "assistant", "content": PREFIXO_CORRETORA + "Oi, sou a Branca"},
        {"role": "user", "content": descrever("audio", None)},
        {"role": "user", "content": "Quanto custa?"},
        {"role": "user", "content": "É em Interlagos?"},
    ]


def test_cpf_nao_vai_para_a_ia_nem_do_historico_antigo():
    # O histórico pode ter sido gravado antes de o CPF sair na leitura.
    ia = IAFalsa()
    historico = [
        Registro("lead", "meu cpf é 529.982.247-25"),
        Registro("corretora", "anotei 52998224725"),
        Registro("agente", "Oie!"),
    ]

    respond(["é 529982247-25 mesmo"], history=historico, llm=ia)

    (chat,) = ia.chamadas
    assert [m["content"] for m in chat[1:]] == [
        "meu cpf é [CPF removido]",
        PREFIXO_CORRETORA + "anotei [CPF removido]",
        "Oie!",
        "é [CPF removido] mesmo",
    ]


def test_historico_leva_so_as_ultimas_30_mensagens_por_padrao(monkeypatch):
    monkeypatch.delenv("LLM_MAX_HISTORY_MESSAGES", raising=False)
    ia = IAFalsa()
    # O agente já falou lá no começo: sem isso, é o primeiro contato e vai a abertura.
    historico = [Registro("agente", "Oie!"), *(Registro("lead", f"mensagem {i}") for i in range(50))]

    respond(["Oi"], history=historico, llm=ia)

    (chat,) = ia.chamadas
    # Prompt de sistema sempre primeiro, mensagem nova sempre por último.
    assert chat[0] == {"role": "system", "content": mensagem_de_sistema()}
    assert chat[-1] == {"role": "user", "content": "Oi"}
    assert [m["content"] for m in chat[1:-1]] == [f"mensagem {i}" for i in range(20, 50)]


def test_limite_do_historico_vem_de_llm_max_history_messages(monkeypatch):
    monkeypatch.setenv("LLM_MAX_HISTORY_MESSAGES", "3")
    ia = IAFalsa()
    historico = [Registro("agente", "Oie!"), *(Registro("lead", f"mensagem {i}") for i in range(30))]

    respond(["Oi"], history=historico, llm=ia)

    assert [m["content"] for m in ia.chamadas[0][1:-1]] == ["mensagem 27", "mensagem 28", "mensagem 29"]


@pytest.mark.parametrize(
    "mensagens, motivo",
    [
        (["Oi", "Tenho nome sujo"], HandoffReason.NAME_RESTRICTION),
        (["Segue meu RG"], HandoffReason.DOCUMENTS),
        (["Oi", "Sou MEI"], HandoffReason.MEI),
        (["Oi", "Quero falar com a corretora"], HandoffReason.HUMAN_REQUEST),
    ],
)
def test_passagem_na_entrada_nao_chama_a_ia(mensagens, motivo):
    ia = IAFalsa()

    turno = respond(mensagens, llm=ia)

    assert turno.handoff is motivo
    # Primeiro contato: apresentação e depois a ponte fixa do motivo.
    assert turno.baloes == [APRESENTACAO, *ponte(motivo)]
    assert ia.chamadas == []


@pytest.mark.parametrize("mensagem", ["Sou autônoma", "Comprovo renda pelo imposto de renda"])
def test_autonomo_continua_com_a_ia_e_recebe_a_lista(mensagem):
    lista = consultar_documentos("Autonomo")["lista"]
    ia = IAFalsa(pede(("1", "consultar_documentos", '{"tipo_renda": "Autonomo"}')), f"Maravilha!\n\n{lista}")

    turno = respond([mensagem], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is None
    # "Maravilha!" sozinho dá lugar à abertura fixa, e o fechamento entra.
    assert turno.baloes == [f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]


# Resposta real da IA (Groq) a um autônomo, em 22/12: a lista sem a frase de abertura.
RESPOSTA_REAL_SEM_ABERTURA = (
    "RG/CPF ou CNH\nTrês últimos extratos bancários\nComprovante de endereço\nE-mail\n"
    "Certidão de casamento, se for casado no civil\n"
    "Certidão de casamento com a averbação do divórcio, se for divorciado\n\n"
    "Consegue me mandar por aqui mesmo?"
)


def test_lista_sem_abertura_ganha_a_frase_no_mesmo_balao():
    lista = consultar_documentos("Autonomo")["lista"]
    ia = IAFalsa(pede(("1", "consultar_documentos", '{"tipo_renda": "Autonomo"}')), RESPOSTA_REAL_SEM_ABERTURA)

    turno = respond(["só no meu nome"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == [f"{ABERTURA_DA_LISTA}\n{lista}", "Consegue me mandar por aqui mesmo?"]
    assert len(ia.chamadas) == 2


@pytest.mark.parametrize("separador", ["\n", "\n\n"])
@pytest.mark.parametrize("abertura", ["Perfeito! Seguem os documentos:", "Maravilha! Vou te passar o que é necessário:"])
def test_abertura_da_ia_vale_e_nao_duplica(abertura, separador):
    lista = consultar_documentos("CLT")["lista"]

    assert montar_lista(f"{abertura}{separador}{lista}", lista.splitlines()) == [f"{abertura}\n{lista}", FECHAMENTO_DA_LISTA]


def test_abertura_so_no_turno_que_consultou_os_documentos():
    # Sem consultar_documentos no turno, "RG/CPF ou CNH" no começo não é lista da ferramenta.
    ia = IAFalsa("RG/CPF ou CNH serve, pode mandar por aqui!")

    turno = respond(["serve a CNH?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.text == "RG/CPF ou CNH serve, pode mandar por aqui!"
    assert montar_lista("RG/CPF ou CNH", []) is None
    assert montar_lista("", ["RG/CPF ou CNH"]) is None


# Resposta real da IA (Groq) no clt_asks_documents, em 22/12: lista, fechamento
# e a pergunta 5 emendada depois.
RESPOSTA_REAL_COM_PERGUNTA_DEPOIS = (
    "RG/CPF ou CNH\nCarteira de Trabalho Digital\nDois últimos holerites\nExtrato do FGTS, se possuir\n"
    "Comprovante de endereço\nE-mail\nCertidão de casamento, se for casado no civil\n"
    "Certidão de casamento com a averbação do divórcio, se for divorciado\n\n"
    "Consegue me mandar por aqui mesmo?\n\n"
    "Prefere fazer a análise on-line (retorno da Caixa em até 24 h) ou marcar uma visita ao plantão primeiro?"
)


def test_pergunta_depois_do_fechamento_sai():
    lista = consultar_documentos("CLT")["lista"]
    ia = IAFalsa(pede(("1", "consultar_documentos", '{"tipo_renda": "CLT"}')), RESPOSTA_REAL_COM_PERGUNTA_DEPOIS)

    turno = respond(["Sou CLT, que documentos preciso?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == [f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]
    assert "visita" not in turno.text


def test_sem_lista_na_resposta_nada_muda():
    # A IA consultou, mas fez a pergunta 5 antes de mandar a lista.
    lista = consultar_documentos("CLT")["lista"].splitlines()

    assert montar_lista("Perfeito! Prefere fazer a análise on-line ou visitar o plantão primeiro?", lista) is None
    assert montar_lista("Você já tem o comprovante de endereço e o e-mail?", lista) is None


def test_lista_sem_as_certidoes_vira_a_lista_inteira_da_ferramenta(capsys):
    lista = consultar_documentos("Autonomo")["lista"]
    sem_certidoes = "\n".join(l for l in lista.splitlines() if not l.startswith("Certidão"))
    resposta = f"Maravilha! Vou te passar o que é necessário:\n\n{sem_certidoes}\n\nConsegue me mandar por aqui mesmo?"
    ia = IAFalsa(pede(("1", "consultar_documentos", '{"tipo_renda": "Autonomo"}')), resposta)

    turno = respond(["só no meu nome"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == [f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]
    # Sem nova chamada: a consulta e a resposta.
    assert len(ia.chamadas) == 2
    log = capsys.readouterr().out
    assert "mensagem da lista montada pelo código" in log
    assert "Certidão" not in log


@pytest.mark.parametrize(
    "mudar",
    [
        lambda l: "\n".join(f"- {x.lower()}" for x in l).replace("ã", "a"),
        lambda l: "\n".join(x.split(", ", 1)[0] for x in l),
        lambda l: "\n".join(x for x in l if not x.startswith("Certidão de casamento, ")),
        lambda l: "\n".join([l[0], "Título de eleitor", *l[1:]]),
        lambda l: "\n\n".join(l),
        lambda l: "Você vai precisar de " + ", ".join(l) + ".",
    ],
    ids=["marcador", "sem_observacao", "falta_item", "item_inventado", "um_por_balao", "numa_linha_so"],
)
def test_a_lista_e_sempre_a_da_ferramenta(mudar):
    lista = consultar_documentos("CLT")["lista"]

    assert montar_lista(mudar(lista.splitlines()), lista.splitlines()) == [f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]


def test_autonomo_que_manda_o_extrato_passa_pelos_documentos():
    turno = respond(["(o cliente enviou um documento)"], history=JA_CONVERSANDO, llm=IAFalsa(), has_attachment=True)

    assert turno.handoff is HandoffReason.DOCUMENTS


def test_caso_especial_manda_a_ponte_sem_chamar_a_ia():
    ia = IAFalsa()

    turno = respond(["Sou aposentado"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.SPECIAL_CASE
    assert turno.baloes == [*ponte(HandoffReason.SPECIAL_CASE)]
    assert ia.chamadas == []


def test_caso_especial_no_primeiro_contato_se_apresenta_antes_da_ponte():
    turno = respond(["Oi, sou pensionista"], llm=IAFalsa())

    assert turno.baloes == [APRESENTACAO, *ponte(HandoffReason.SPECIAL_CASE)]


def test_anexo_passa_para_a_corretora_sem_chamar_a_ia():
    ia = IAFalsa()

    turno = respond([descrever("image", None)], llm=ia, has_attachment=True)

    assert turno.handoff is HandoffReason.DOCUMENTS
    assert ia.chamadas == []


def test_rascunho_bloqueado_nao_devolve_o_texto():
    ia = IAFalsa("A parcela fica em 800 por mês 😊")

    turno = respond(["Qual a parcela?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.BLOCKED_DRAFT
    assert turno.rule == "installment_amount"
    # O rascunho nunca sai; só a ponte fixa.
    assert "800" not in turno.text
    assert turno.baloes == ponte(HandoffReason.BLOCKED_DRAFT)


def test_resposta_permitida_volta_em_baloes():
    ia = IAFalsa("Oie! 😊\n\nVocê já fez análise de crédito?\n \nOu é seu primeiro contato?")

    turno = respond(["Oi"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is None
    assert turno.baloes == ["Oie! 😊", "Você já fez análise de crédito?", "Ou é seu primeiro contato?"]
    assert turno.text == "Oie! 😊\n\nVocê já fez análise de crédito?\n\nOu é seu primeiro contato?"


def test_normalizar_saida_troca_hifens_e_espacos_especiais():
    texto_ia = "Plantão\u00a0de Campo\u2009Limpo, 2\u202fquartos   \nRG\u2011CPF e pré\u2010análise \t\n\nOk  "

    assert normalizar_saida(texto_ia) == "Plantão de Campo Limpo, 2 quartos\nRG-CPF e pré-análise\n\nOk"


def test_normalizar_saida_tira_invisiveis_e_preserva_os_emojis():
    assert normalizar_saida("RG\u200b\u2060 ok\ufeff") == "RG ok"
    assert normalizar_saida("Oi 👩\u200d💻") == "Oi 👩\u200d💻"


def test_milhar_com_espaco_fino_e_bloqueado_depois_de_normalizar():
    ia = IAFalsa("Dá uns 230\u202f000 de financiamento")

    turno = respond(["Quanto financia?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.BLOCKED_DRAFT
    assert turno.rule == "currency_amount"


def test_mais_de_tres_baloes_junta_o_excedente_no_terceiro():
    assert separar_baloes("a\n\nb\n\nc\n\nd") == ["a", "b", "c\nd"]


def test_quebra_de_linha_simples_fica_no_mesmo_balao():
    assert separar_baloes("Oie!\nTudo bem?") == ["Oie!\nTudo bem?"]


# --- Ferramentas -------------------------------------------------------------


def test_sem_tool_call_responde_em_uma_chamada(capsys):
    ia = IAFalsa("Oie!")

    turno = respond(["Oi"], history=JA_CONVERSANDO, llm=ia)

    assert turno.text == "Oie!"
    assert (turno.ferramentas, turno.rodadas) == ([], 0)
    assert ia.escolhas == ["auto"]
    assert "Ferramentas:" not in capsys.readouterr().out


def test_loop_executa_a_ferramenta_e_devolve_o_resultado_para_a_ia(capsys):
    ia = IAFalsa(
        pede(("call_1", "consultar_regioes", '{"zona_sp": "Zona Sul"}')),
        "Tem sim, em Interlagos! 😊\n\nQuer agendar uma visita?",
    )

    turno = respond(["Tem algo perto de Interlagos?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == ["Tem sim, em Interlagos! 😊", "Quer agendar uma visita?"]
    assert (turno.ferramentas, turno.rodadas) == (["consultar_regioes"], 1)
    assert ia.escolhas == ["auto", "auto"]
    segunda = ia.chamadas[1]
    # Só os campos que o provedor aceita de volta: nada de refusal e afins.
    assert segunda[-2] == {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": "consultar_regioes", "arguments": '{"zona_sp": "Zona Sul"}'},
            }
        ],
    }
    assert segunda[-1]["role"] == "tool"
    assert segunda[-1]["tool_call_id"] == "call_1"
    resultado = json.loads(segunda[-1]["content"])
    assert "Interlagos" in [r["regiao"] for r in resultado["regioes"]]
    assert "observacao_interna" not in segunda[-1]["content"]
    assert "Ferramentas: rodadas=1 chamadas=consultar_regioes" in capsys.readouterr().out


def test_duas_ferramentas_na_mesma_rodada():
    ia = IAFalsa(
        pede(
            ("a", "consultar_regioes", "{}"),
            ("b", "consultar_horarios_plantao", '{"dia_semana": "Sábado"}'),
        ),
        "Maravilha!",
    )

    turno = respond(["Onde tem e que horas posso ir sábado?"], history=JA_CONVERSANDO, llm=ia)

    assert (turno.ferramentas, turno.rodadas) == (["consultar_regioes", "consultar_horarios_plantao"], 1)
    assert [(m["role"], m.get("tool_call_id")) for m in ia.chamadas[1][-3:]] == [
        ("assistant", None),
        ("tool", "a"),
        ("tool", "b"),
    ]


def test_estouro_de_rodadas_forca_resposta_em_texto(capsys):
    # A IA pediria ferramenta para sempre; a terceira chamada vai com "none".
    ia = IAFalsa(
        pede(("1", "consultar_regioes", "{}")),
        pede(("2", "consultar_documentos", '{"tipo_renda": "CLT"}')),
        pede(("3", "consultar_horarios_plantao", "{}"), conteudo="Vou confirmar com a Corretora Branca 😊"),
    )

    turno = respond(["Me conta tudo"], history=JA_CONVERSANDO, llm=ia)

    assert ia.escolhas == ["auto"] * MAX_RODADAS_FERRAMENTAS + ["none"]
    assert len(ia.chamadas) == MAX_RODADAS_FERRAMENTAS + 1
    # A tool_call que veio mesmo com "none" não é executada; o texto é a resposta.
    assert turno.text == "Vou confirmar com a Corretora Branca 😊"
    assert (turno.ferramentas, turno.rodadas) == (["consultar_regioes", "consultar_documentos"], 2)
    assert "Ferramentas: rodadas=2 chamadas=consultar_regioes,consultar_documentos" in capsys.readouterr().out


def test_estouro_sem_texto_vira_resposta_vazia():
    ia = IAFalsa(pede(("1", "consultar_regioes", "{}")))

    turno = respond(["Oi"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == []
    assert turno.handoff is None


def test_ferramenta_desconhecida_volta_erro_para_a_ia_e_nao_vai_ao_log(capsys):
    ia = IAFalsa(pede(("x", "meu_cpf_e_12345678900", "{}")), "Oie!")

    turno = respond(["Oi"], history=JA_CONVERSANDO, llm=ia)

    assert turno.text == "Oie!"
    assert "erro" in json.loads(ia.chamadas[1][-1]["content"])
    log = capsys.readouterr().out
    assert "chamadas=desconhecida" in log
    assert "12345678900" not in log


def test_log_nao_leva_argumentos_nem_resultados(capsys):
    ia = IAFalsa(pede(("1", "consultar_documentos", '{"tipo_renda": "Autonomo"}')), "Maravilha!")

    respond(["Quais documentos?"], llm=ia)

    log = capsys.readouterr().out
    assert "Autonomo" not in log
    assert "extratos" not in log
    assert "tipo_renda" not in log


def test_so_o_texto_final_passa_pelo_check_outbound():
    # O resultado da ferramenta não é rascunho; o texto final com preço é.
    ia = IAFalsa(pede(("1", "consultar_regioes", "{}")), "A parcela fica em 800 por mês 😊")

    turno = respond(["Qual a parcela em Interlagos?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.BLOCKED_DRAFT
    assert "800" not in turno.text
    assert turno.ferramentas == ["consultar_regioes"]


VISITA = '{"motivo": "visita_escolhida", "dia": "Segunda-feira, 14/12", "horario": "11h", "local": "Interlagos"}'
OFERTA = [
    *JA_CONVERSANDO,
    Registro("lead", "quero visitar de manhã"),
    Registro("agente", "Tenho segunda-feira, 14/12, às 9h ou às 11h. Qual horário fica melhor?"),
]


@pytest.fixture
def sexta_11_12(monkeypatch):
    monkeypatch.setattr(ferramentas, "agora", lambda: datetime(2026, 12, 11, 10, tzinfo=SAO_PAULO))


def test_passagem_valida_encerra_o_turno_sem_chamar_a_ia_de_novo(sexta_11_12):
    historico = [
        *OFERTA,
        Registro("lead", "11h"),
        Registro("agente", "Fica melhor no plantão de Campo Limpo ou no de Interlagos?"),
    ]
    ia = IAFalsa(pede(("1", "passar_para_corretora", VISITA), conteudo="Vou passar pra ela!"), "não deveria sair")

    turno = respond(["no de Interlagos"], history=historico, llm=ia)

    assert len(ia.chamadas) == 1
    assert turno.handoff is HandoffReason.VISIT_CHOSEN
    assert turno.detalhe == {"dia": "segunda-feira, 14/12", "horario": "11h", "local": "Interlagos"}
    assert turno.baloes == [
        "Maravilha! Anotei aqui: segunda-feira, 14/12, às 11h, no plantão de Interlagos 😊",
        "Vou passar pra Corretora Branca, e ela confirma com você por aqui.",
    ]
    assert turno.ferramentas == ["passar_para_corretora"]


# Duas perguntas de valor já respondidas: a próxima é a 3ª.
DUAS_PERGUNTAS_DE_VALOR = [
    *JA_CONVERSANDO,
    Registro("lead", "qual o valor do apartamento?"),
    Registro("agente", "Depende do que a Caixa aprovar pro seu perfil. Prefere análise on-line ou visita?"),
    Registro("lead", "mas mais ou menos quanto fica?"),
    Registro("agente", "Entendo! Te mando a lista de documentos ou dois horários de visita?"),
]
INSISTIU = '{"motivo": "insistiu_em_valor"}'


def test_passagem_sem_visita_manda_a_ponte_do_motivo():
    ia = IAFalsa(pede(("1", "passar_para_corretora", INSISTIU)))

    turno = respond(["mas quanto é???"], history=DUAS_PERGUNTAS_DE_VALOR, llm=ia)

    assert turno.handoff is HandoffReason.INSISTED_ON_PRICE
    assert turno.detalhe is None
    assert turno.baloes == ponte(HandoffReason.INSISTED_ON_PRICE)


def test_insistiu_em_valor_na_primeira_pergunta_volta_erro_com_o_passo_1(capsys):
    ia = IAFalsa(pede(("1", "passar_para_corretora", INSISTIU)), "Depende do que a Caixa aprovar pro seu perfil!")

    turno = respond(["qual o valor do apartamento?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is None
    assert turno.baloes == ["Depende do que a Caixa aprovar pro seu perfil!"]
    erro = json.loads(ia.chamadas[1][-1]["content"])["erro"]
    assert "1ª pergunta de valor" in erro and "passo 1 da seção Valor" in erro
    saida = capsys.readouterr().out
    assert "insistiu_em_valor recusada" in saida and "apartamento" not in saida


def test_insistiu_em_valor_na_segunda_pergunta_volta_erro_com_o_passo_2():
    historico = DUAS_PERGUNTAS_DE_VALOR[:4]
    ia = IAFalsa(pede(("1", "passar_para_corretora", INSISTIU)), "Te mando a lista de documentos?")

    turno = respond(["mas mais ou menos quanto fica?"], history=historico, llm=ia)

    assert turno.handoff is None
    erro = json.loads(ia.chamadas[1][-1]["content"])["erro"]
    assert "2ª pergunta de valor" in erro and "passo 2 da seção Valor" in erro


def test_insistiu_em_valor_na_terceira_pergunta_passa():
    ia = IAFalsa(pede(("1", "passar_para_corretora", INSISTIU)))

    turno = respond(["só quero saber o preço"], history=DUAS_PERGUNTAS_DE_VALOR, llm=ia)

    assert len(ia.chamadas) == 1
    assert turno.handoff is HandoffReason.INSISTED_ON_PRICE


def test_insistiu_em_valor_na_segunda_pergunta_com_recusa_dos_caminhos_passa():
    historico = DUAS_PERGUNTAS_DE_VALOR[:4]
    ia = IAFalsa(pede(("1", "passar_para_corretora", INSISTIU)))

    turno = respond(["não quero nada disso, só quero saber o preço"], history=historico, llm=ia)

    assert turno.handoff is HandoffReason.INSISTED_ON_PRICE


# Roteiro da corretora: a pergunta de valor feita antes da abertura ainda não
# teve resposta e não conta; a feita depois dela é a 1ª.
VALOR_ANTES_DA_ABERTURA = [
    Registro("lead", "qual o valor?"),
    *(Registro("agente", b) for b in roteiro.abertura(None, datetime(2026, 12, 22, 15, tzinfo=SAO_PAULO))),
]
PASSO_1 = "Depende do que a Caixa aprovar pro seu perfil. Prefere análise on-line ou visita?"
PASSO_2 = "Entendo! Te mando a lista de documentos ou dois horários de visita?"


def _insiste(mensagem, historico):
    ia = IAFalsa(pede(("1", "passar_para_corretora", INSISTIU)), "Depende da análise da Caixa!")
    return respond([mensagem], history=historico, llm=ia), ia


def test_valor_antes_da_abertura_nao_conta_e_a_seguinte_e_a_1a():
    turno, ia = _insiste("podemos, mas quanto fica?", VALOR_ANTES_DA_ABERTURA)

    assert turno.handoff is None
    assert "1ª pergunta de valor" in json.loads(ia.chamadas[1][-1]["content"])["erro"]


def test_valor_antes_da_abertura_a_2a_depois_dela_nao_passa():
    historico = [*VALOR_ANTES_DA_ABERTURA, Registro("lead", "podemos, mas quanto fica?"), Registro("agente", PASSO_1)]

    turno, ia = _insiste("mas mais ou menos, qual o valor?", historico)

    assert turno.handoff is None
    assert "2ª pergunta de valor" in json.loads(ia.chamadas[1][-1]["content"])["erro"]


def test_valor_antes_da_abertura_a_3a_depois_dela_passa():
    historico = [
        *VALOR_ANTES_DA_ABERTURA,
        Registro("lead", "podemos, mas quanto fica?"),
        Registro("agente", PASSO_1),
        Registro("lead", "mas mais ou menos, qual o valor?"),
        Registro("agente", PASSO_2),
    ]

    turno, ia = _insiste("só quero saber o preço", historico)

    assert len(ia.chamadas) == 1
    assert turno.handoff is HandoffReason.INSISTED_ON_PRICE


def test_valor_antes_da_abertura_recusa_dos_caminhos_na_2a_passa():
    historico = [*VALOR_ANTES_DA_ABERTURA, Registro("lead", "podemos, mas quanto fica?"), Registro("agente", PASSO_1)]

    turno, _ = _insiste("não quero nada disso, só quero saber o preço", historico)

    assert turno.handoff is HandoffReason.INSISTED_ON_PRICE


def test_valor_antes_da_abertura_da_manha_tambem_nao_conta():
    manha = datetime(2026, 12, 22, 9, tzinfo=SAO_PAULO)
    historico = [
        Registro("lead", "qual o valor?"),
        Registro("agente", BOAS_VINDAS),
        *(Registro("agente", b) for b in roteiro.abertura(None, manha, depois_da_boas_vindas=True)),
    ]

    turno, ia = _insiste("pode, quanto é a parcela?", historico)

    assert turno.handoff is None
    assert "1ª pergunta de valor" in json.loads(ia.chamadas[1][-1]["content"])["erro"]


def test_textos_do_lead_que_contam_sem_abertura_conta_tudo():
    assert textos_do_lead_que_contam(DUAS_PERGUNTAS_DE_VALOR, ["e o preço?"]) == [
        "Oi",
        "qual o valor do apartamento?",
        "mas mais ou menos quanto fica?",
        "e o preço?",
    ]
    assert textos_do_lead_que_contam(VALOR_ANTES_DA_ABERTURA, ["quanto fica?"]) == ["quanto fica?"]


def test_irritado_passa_sem_contar_perguntas_de_valor():
    ia = IAFalsa(pede(("1", "passar_para_corretora", '{"motivo": "irritado"}')))

    turno = respond(["que atendimento horrível"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.ANGRY


def test_sem_horario_manda_a_ponte_com_a_preferencia():
    pedido = '{"motivo": "sem_horario", "preferencia": "sábado de manhã"}'
    ia = IAFalsa(pede(("1", "passar_para_corretora", pedido)))

    turno = respond(["sábado de manhã fica melhor"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.NO_TIME_FITS
    assert turno.detalhe == {"preferencia": "sábado de manhã"}
    assert turno.baloes == ponte(HandoffReason.NO_TIME_FITS, {"preferencia": "sábado de manhã"})
    assert "sábado de manhã" in turno.text


def test_sem_horario_com_preferencia_que_quebra_a_trava_vira_rascunho_bloqueado():
    pedido = '{"motivo": "sem_horario", "preferencia": "parcela de 800 por mês"}'
    ia = IAFalsa(pede(("1", "passar_para_corretora", pedido)))

    turno = respond(["nenhum serve"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.BLOCKED_DRAFT
    assert "800" not in turno.text


def test_sem_horario_sem_preferencia_volta_erro_e_a_ia_pergunta():
    ia = IAFalsa(pede(("1", "passar_para_corretora", '{"motivo": "sem_horario"}')), "Qual dia e horário ficam melhor pra você?")

    turno = respond(["nenhum desses dá"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is None
    assert "falta preferencia" in json.loads(ia.chamadas[1][-1]["content"])["erro"]


def test_visita_com_local_que_o_lead_nao_escolheu_volta_erro_e_a_ia_pergunta(sexta_11_12, capsys):
    ia = IAFalsa(pede(("1", "passar_para_corretora", VISITA)), "Qual plantão fica melhor pra você?")

    turno = respond(["pode ser às 11h"], history=OFERTA, llm=ia)

    assert turno.handoff is None
    assert turno.baloes == ["Qual plantão fica melhor pra você?"]
    resultado = json.loads(ia.chamadas[1][-1]["content"])
    assert "ainda não escolheu o plantão" in resultado["erro"]
    log = capsys.readouterr().out
    assert "Passagem: visita recusada" in log and "Interlagos" not in log


@pytest.mark.parametrize("erro", ["limite", "incompleta"])
def test_erros_do_provedor_no_meio_do_loop_sobem_iguais(erro):
    from app.llm import LimiteDoProvedor, RespostaIncompleta

    excecao = LimiteDoProvedor("limite_de_requisicoes", 429, 3) if erro == "limite" else RespostaIncompleta("length")

    class IAQueFalhaNaSegunda(IAFalsa):
        def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
            if self.chamadas:
                raise excecao
            return super().chamar(mensagens, ferramentas, escolha_ferramenta)

    with pytest.raises(type(excecao)):
        respond(["Oi"], history=JA_CONVERSANDO, llm=IAQueFalhaNaSegunda(pede(("1", "consultar_regioes", "{}"))))


def test_log_marca_vazio_quando_a_ferramenta_nao_encontra(capsys):
    ia = IAFalsa(
        pede(("1", "consultar_regioes", '{"zona_sp": "Zona Leste"}'), ("2", "consultar_regioes", '{"regiao": "Interlagos"}')),
        "Na Zona Leste ainda não, mas na Zona Sul tem!",
    )

    turno = respond(["Tem na Zona Leste?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.ferramentas == ["consultar_regioes:vazio", "consultar_regioes"]
    log = capsys.readouterr().out
    assert "chamadas=consultar_regioes:vazio,consultar_regioes" in log
    assert "Leste" not in log


# --- Apresentação ---------------------------------------------------------------


def test_primeiro_contato_recebe_a_abertura_sem_chamar_a_ia():
    ia = IAFalsa("não devia ser chamada")
    tarde = datetime(2026, 12, 22, 15, 0, tzinfo=SAO_PAULO)

    turno = respond(["Tem algo em Interlagos?"], history=[Registro("lead", "Oi")], llm=ia, perfil="ERICK Souza", momento=tarde)

    assert ia.chamadas == []
    assert turno.handoff is None
    assert turno.baloes == roteiro.abertura("Erick", tarde)
    assert turno.baloes[0] == "Olá Erick, boa tarde!"


def test_abertura_sem_nome_do_perfil():
    turno = respond(["Oi"], llm=IAFalsa(), perfil="Loja da Ana", momento=datetime(2026, 12, 22, 9, 0, tzinfo=SAO_PAULO))

    assert turno.baloes[0] == "Olá, bom dia!"


def test_quem_so_recebeu_a_boas_vindas_recebe_a_abertura_sem_se_apresentar_de_novo():
    ia = IAFalsa("não devia ser chamada")
    manha = datetime(2026, 12, 22, 7, 0, tzinfo=SAO_PAULO)
    historico = [Registro("lead", "Oi, vi o anúncio"), Registro("agente", BOAS_VINDAS)]

    turno = respond(["Bom dia"], history=historico, llm=ia, momento=manha)

    assert ia.chamadas == []
    assert turno.baloes == roteiro.abertura(None, manha, depois_da_boas_vindas=True)


def test_passagem_na_primeira_mensagem_vem_antes_da_abertura():
    turno = respond(["Sou MEI, consigo financiar?"], llm=IAFalsa())

    assert turno.handoff is HandoffReason.MEI
    assert turno.baloes == [APRESENTACAO, *ponte(HandoffReason.MEI)]


@pytest.mark.parametrize("autor", ["agente", "corretora"])
def test_sem_abertura_depois_que_alguem_da_corretora_falou(autor):
    ia = IAFalsa("Maravilha!")

    turno = respond(["Sou CLT"], history=[Registro("lead", "Oi"), Registro(autor, "Oi!")], llm=ia)

    assert turno.baloes == ["Maravilha!"]


def test_rascunho_bloqueado_vai_so_com_a_ponte():
    bloqueado = respond(["Qual a parcela?"], history=JA_CONVERSANDO, llm=IAFalsa("A parcela fica em 800 por mês"))
    assert bloqueado.handoff is HandoffReason.BLOCKED_DRAFT
    assert bloqueado.baloes == ponte(HandoffReason.BLOCKED_DRAFT)


def test_precisa_de_abertura():
    assert precisa_de_abertura([])
    assert precisa_de_abertura([Registro("lead", "Oi"), Registro("agente", BOAS_VINDAS)])
    assert not precisa_de_abertura([Registro("lead", "Oi"), Registro("agente", "Olá, boa tarde!")])
    assert not precisa_de_abertura([Registro("corretora", "Oi, sou a Branca")])


def test_primeiro_contato():
    assert primeiro_contato([])
    assert primeiro_contato([Registro("lead", "Oi"), Registro("lead", None, tipo="audio")])
    assert not primeiro_contato([Registro("lead", "Oi"), Registro("agente", "Oie!")])


# --- Data no prompt ---------------------------------------------------------------


def test_mensagem_de_sistema_termina_com_a_data_de_hoje(monkeypatch):
    # 02h UTC de 17/12 ainda é 16/12 em São Paulo.
    monkeypatch.setattr(ferramentas, "agora", lambda: datetime(2026, 12, 17, 2, 0, tzinfo=timezone.utc))
    ia = IAFalsa()

    respond(["Oi"], history=JA_CONVERSANDO, llm=ia)

    sistema = ia.chamadas[0][0]["content"]
    assert sistema.startswith(prompt_do_sistema())
    assert sistema.endswith("\n\nLançamento do anúncio de agora: Guido Caloi.\n\nHoje é quarta-feira, 16/12/2026.")


# --- registrar_lead ------------------------------------------------------------------


def test_rodada_so_de_registro_nao_gasta_as_rodadas_de_ferramentas():
    ia = IAFalsa(
        pede(("r", "registrar_lead", '{"vinculo": "clt"}')),
        pede(("1", "consultar_regioes", "{}")),
        pede(("2", "consultar_documentos", '{"tipo_renda": "CLT"}')),
        "Maravilha!",
    )

    turno = respond(["Sou registrado, o que preciso?"], history=JA_CONVERSANDO, llm=ia)

    # A rodada do registro é a extra: as duas de consulta continuam valendo.
    assert ia.escolhas == ["auto", "auto", "auto", "none"]
    assert turno.text == "Maravilha!"
    assert turno.lead == {"vinculo": "clt"}
    assert turno.rodadas == 3


def test_so_uma_rodada_extra_de_registro_por_turno():
    ia = IAFalsa(
        pede(("r1", "registrar_lead", '{"vinculo": "clt"}')),
        pede(("r2", "registrar_lead", '{"renda_bruta": 3000}')),
        pede(("r3", "registrar_lead", '{"regiao_atual": "Grajaú"}')),
        pede(("r4", "registrar_lead", '{"estagio": "primeiro_contato"}'), conteudo="Perfeito!"),
    )

    turno = respond(["Oi"], history=JA_CONVERSANDO, llm=ia)

    # 1 extra + MAX_RODADAS_FERRAMENTAS; na quarta chamada, "none".
    assert len(ia.chamadas) == MAX_RODADAS_FERRAMENTAS + 2
    assert ia.escolhas[-1] == "none"
    assert turno.text == "Perfeito!"
    # O registro que veio com "none" é aproveitado sem nova chamada.
    assert turno.lead == {
        "vinculo": "clt",
        "renda_bruta": 3000.0,
        "regiao_atual": "Grajaú",
        "estagio": "primeiro_contato",
    }


def test_registro_junto_com_texto_nao_chama_a_ia_de_novo():
    ia = IAFalsa(pede(("r", "registrar_lead", '{"composicao_renda": "composta"}'), conteudo="Perfeito!\n\nVocê trabalha registrado?"))

    turno = respond(["Vou juntar com meu marido"], history=JA_CONVERSANDO, llm=ia)

    assert len(ia.chamadas) == 1
    assert turno.baloes == ["Perfeito!", "Você trabalha registrado?"]
    assert turno.lead == {"composicao_renda": "composta"}
    assert turno.ferramentas == ["registrar_lead"]


def test_registro_com_texto_ainda_passa_pelo_check_outbound():
    ia = IAFalsa(pede(("r", "registrar_lead", '{"renda_bruta": 3000}'), conteudo="A parcela fica em R$ 500"))

    turno = respond(["Ganho 3 mil"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.BLOCKED_DRAFT
    assert "500" not in turno.text
    # Rascunho bloqueado também é passagem: o que o lead contou vai junto.
    assert turno.lead == {"renda_bruta": 3000.0}


def test_turno_que_termina_em_passagem_leva_os_dados_do_lead():
    ia = IAFalsa(
        pede(
            ("r", "registrar_lead", '{"regiao_interesse": "Interlagos"}'),
            ("p", "passar_para_corretora", '{"motivo": "irritado"}'),
        )
    )

    turno = respond(["Já falei que é Interlagos!!"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is HandoffReason.ANGRY
    assert turno.lead == {"regiao_interesse": "Interlagos"}
    assert len(ia.chamadas) == 1


def test_registro_invalido_volta_erro_e_nao_entra_na_ficha():
    ia = IAFalsa(pede(("r", "registrar_lead", '{"renda_bruta": "três mil"}')), "Perfeito!")

    turno = respond(["Ganho três mil"], history=JA_CONVERSANDO, llm=ia)

    assert turno.lead is None
    assert "renda_bruta deve ser um número" in ia.chamadas[1][-1]["content"]


def test_registro_mais_novo_vence_campo_a_campo():
    ia = IAFalsa(
        pede(
            ("a", "registrar_lead", '{"renda_bruta": 3000, "vinculo": "clt"}'),
            ("b", "registrar_lead", '{"renda_bruta": 3200}'),
        ),
        "Anotado!",
    )

    assert respond(["Na verdade 3200"], history=JA_CONVERSANDO, llm=ia).lead == {"renda_bruta": 3200.0, "vinculo": "clt"}


def test_log_do_registro_nao_leva_os_valores(capsys):
    ia = IAFalsa(pede(("r", "registrar_lead", '{"renda_bruta": 4321, "regiao_atual": "Grajaú"}')), "Perfeito!")

    respond(["Ganho 4321 e moro no Grajaú"], history=JA_CONVERSANDO, llm=ia)

    log = capsys.readouterr().out
    assert "Ferramentas: rodadas=1 chamadas=registrar_lead" in log
    assert "4321" not in log and "Grajaú" not in log


# --- Parêntese explicativo ------------------------------------------------------


@pytest.mark.parametrize(
    "resposta, esperada",
    [
        # Respostas reais da IA (Groq), dezembro de 2026.
        ("Você trabalha registrado (CLT) ou é autônomo?", "Você trabalha registrado ou é autônomo?"),
        (
            "Sem problema! Enquanto o RG fica pronto, você pode enviar a CNH (ou outro documento com foto) "
            "que está na lista. Consegue me mandar por aqui mesmo?",
            "Sem problema! Enquanto o RG fica pronto, você pode enviar a CNH que está na lista. "
            "Consegue me mandar por aqui mesmo?",
        ),
    ],
)
def test_parentese_explicativo_sai_sem_passagem_nem_nova_chamada(resposta, esperada, capsys):
    ia = IAFalsa(resposta)

    turno = respond(["e agora?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is None
    assert turno.text == esperada
    assert len(ia.chamadas) == 1
    log = capsys.readouterr().out
    assert "Resposta: parêntese explicativo tirado" in log
    assert "CLT" not in log and "documento com foto" not in log


@pytest.mark.parametrize(
    "endereco",
    [
        "Av. Guido Caloi, 1002, Jardim São Luís (Santo Amaro), São Paulo - SP, CEP 05802-140",
        "Estrada do Campo Limpo, 1501, Vila Prel (Horto do Ipê), São Paulo - SP, CEP 05777-001",
    ],
)
def test_parentese_do_endereco_do_plantao_fica_mesmo_sem_consulta_no_turno(endereco, capsys):
    resposta = f"Perfeito! O plantão fica na {endereco}."
    ia = IAFalsa(resposta)

    turno = respond(["onde fica mesmo?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.ferramentas == []
    assert turno.text == resposta
    assert "parêntese" not in capsys.readouterr().out


def test_item_da_lista_com_parentese_vira_a_linha_da_ferramenta():
    assert tirar_parenteses("Extrato do FGTS (se possuir)") == "Extrato do FGTS, se possuir"
    assert tirar_parenteses("Maravilha!\n- Certidão de casamento (se for casado no civil)\nE-mail") == (
        "Maravilha!\nCertidão de casamento, se for casado no civil\nE-mail"
    )


def test_texto_sem_parentese_nao_muda():
    texto = "Maravilha! Você já visitou ou fez análise de crédito, ou é o seu primeiro contato? 😊"
    assert tirar_parenteses(texto) == texto


def test_resposta_so_de_parentese_fica_como_veio():
    assert tirar_parenteses("(sem problema)") == "(sem problema)"


# --- Contato anterior na resposta à pergunta 1 ---------------------------------

PERGUNTA_1 = [
    Registro("lead", "Oi"),
    Registro("agente", "Olá, boa tarde!"),
    Registro("lead", "pode sim"),
    Registro("agente", "Você já visitou ou fez análise de crédito, ou é o seu primeiro contato?"),
]


def test_passagem_na_resposta_a_pergunta_1_anota_o_contato_com_o_texto_do_lead():
    ia = IAFalsa("não devia ser chamada")

    turno = respond(["já fiz análise e reprovou por restrição no nome"], history=PERGUNTA_1, llm=ia)

    assert ia.chamadas == []
    assert turno.handoff is HandoffReason.NAME_RESTRICTION
    assert turno.lead == {
        "contato_anterior": True,
        "motivo_contato_anterior": "já fiz análise e reprovou por restrição no nome",
    }


def test_motivo_da_passagem_sem_cpf_e_curto():
    texto = "já fiz análise, meu cpf 529.982.247-25 tá com restrição " + "e mais coisa " * 30

    turno = respond([texto], history=PERGUNTA_1, llm=IAFalsa())

    motivo = turno.lead["motivo_contato_anterior"]
    assert "529" not in motivo and "[CPF removido]" in motivo
    assert len(motivo) <= 200


def test_passagem_fora_da_pergunta_1_ou_sem_contato_anterior_nao_anota():
    assert respond(["tô com restrição no nome"], history=PERGUNTA_1, llm=IAFalsa()).lead is None
    assert respond(["já fiz análise e reprovou por restrição"], history=JA_CONVERSANDO, llm=IAFalsa()).lead is None



# --- Explicação do programa --------------------------------------------------------


def test_explicar_programa_encerra_o_turno_com_a_explicacao_sem_nova_chamada():
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "nao"}')))

    turno = respond(["é meu primeiro contato"], history=PERGUNTA_1, llm=ia)

    assert len(ia.chamadas) == 1
    assert turno.baloes == roteiro.explicacao()
    assert turno.lead == {"contato_anterior": False, "estagio": "primeiro_contato"}
    assert turno.ferramentas == ["explicar_programa"]


def test_balao_da_ia_antes_da_explicacao_sem_repetir_a_pergunta_3():
    resposta = pede(
        ("1", "explicar_programa", '{"contato_anterior": "sim", "motivo": "reprovou por renda"}'),
        conteudo="Temos sim opção na Guido Caloi!\n\nHoje o seu interesse é apenas em seu nome?",
    )

    turno = respond(["já fiz análise, reprovou por renda. tem na Guido?"], history=PERGUNTA_1, llm=IAFalsa(resposta))

    assert turno.baloes == ["Temos sim opção na Guido Caloi!", *roteiro.explicacao()]
    assert turno.lead == {"contato_anterior": True, "motivo_contato_anterior": "reprovou por renda"}


def test_balao_bloqueado_antes_da_explicacao_vira_passagem():
    resposta = pede(("1", "explicar_programa", '{"contato_anterior": "nao"}'), conteudo="A parcela fica em 800 por mês")

    turno = respond(["primeiro contato, quanto é a parcela?"], history=PERGUNTA_1, llm=IAFalsa(resposta))

    assert turno.handoff is HandoffReason.BLOCKED_DRAFT
    assert turno.rule == "installment_amount"


def test_explicacao_ja_enviada_volta_erro_para_a_ia():
    historico = [*PERGUNTA_1, Registro("lead", "primeiro"), *(Registro("agente", b) for b in roteiro.explicacao())]
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "nao"}')), "Você trabalha registrado ou é autônomo?")

    turno = respond(["só no meu nome"], history=historico, llm=ia)

    assert len(ia.chamadas) == 2
    assert "já foi enviada" in ia.chamadas[1][-1]["content"]
    assert turno.baloes == ["Você trabalha registrado ou é autônomo?"]


def test_pergunta_3_sem_a_ferramenta_vira_a_explicacao(capsys):
    ia = IAFalsa("Perfeito! O financiamento é pela Caixa.\n\nHoje o seu interesse é em financiamento apenas em seu nome?")

    turno = respond(["é meu primeiro contato"], history=PERGUNTA_1, llm=ia)

    assert turno.baloes == roteiro.explicacao()
    assert "Explicação: pergunta 3 sem a ferramenta, a sequência vai no lugar" in capsys.readouterr().out


def test_pergunta_3_depois_da_explicacao_fica_como_a_ia_escreveu():
    historico = [*PERGUNTA_1, *(Registro("agente", b) for b in roteiro.explicacao())]
    ia = IAFalsa("Desculpa, não entendi: é só no seu nome ou vai juntar a renda com mais alguém?")

    turno = respond(["hã?"], history=historico, llm=ia)

    assert turno.baloes == ["Desculpa, não entendi: é só no seu nome ou vai juntar a renda com mais alguém?"]


@pytest.mark.parametrize(
    "texto, pergunta",
    [
        ("Hoje o seu interesse é em financiamento apenas em seu nome ou pretende juntar a renda com mais alguém?", True),
        ("É só no seu nome?", True),
        ("Dá pra juntar a renda de até 3 pessoas.", False),
        ("Você trabalha registrado ou é autônomo?", False),
        # Resposta, não pergunta: a frase não termina em "?".
        ("Pode juntar a renda com mais alguém sim, até amigo 😊", False),
        ("Pode ser só no seu nome sim. Você já visitou ou fez análise de crédito?", False),
        ("Pode sim! Hoje é só no seu nome ou vai juntar a renda com outra pessoa?", True),
    ],
)
def test_faz_pergunta_3(texto, pergunta):
    assert faz_pergunta_3(texto) is pergunta


PERGUNTA_1_DA_IA = "Me conta: você já visitou ou fez análise de crédito, ou é o seu primeiro contato?"


@pytest.mark.parametrize(
    "resposta",
    [
        f"Pode juntar a renda com mais alguém sim, até amigo 😊\n\n{PERGUNTA_1_DA_IA}",
        f"Pode ser só no seu nome sim.\n\n{PERGUNTA_1_DA_IA}",
    ],
)
def test_resposta_com_o_assunto_da_pergunta_3_nao_vira_a_explicacao(resposta):
    turno = respond(["posso juntar renda?"], history=JA_CONVERSANDO, llm=IAFalsa(resposta))

    assert turno.baloes == resposta.split("\n\n")


def test_balao_que_responde_sobre_juntar_renda_fica_antes_da_explicacao():
    resposta = pede(
        ("1", "explicar_programa", '{"contato_anterior": "nao"}'),
        conteudo="Pode juntar a renda com outra pessoa sim\n\nHoje o seu interesse é apenas em seu nome?",
    )

    turno = respond(["primeiro contato. posso juntar com meu irmão?"], history=PERGUNTA_1, llm=IAFalsa(resposta))

    assert turno.baloes == ["Pode juntar a renda com outra pessoa sim", *roteiro.explicacao()]


def test_pergunta_3_no_mesmo_balao_sai_e_o_resto_fica():
    resposta = pede(
        ("1", "explicar_programa", '{"contato_anterior": "nao"}'),
        conteudo="Temos sim na Guido Caloi! É só no seu nome ou vai juntar a renda com alguém?",
    )

    turno = respond(["primeiro. tem na Guido?"], history=PERGUNTA_1, llm=IAFalsa(resposta))

    assert turno.baloes == ["Temos sim na Guido Caloi!", *roteiro.explicacao()]



def test_documentos_no_passado_na_resposta_a_pergunta_1_vao_para_a_ia():
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "sim"}')))

    turno = respond(["ja mandei os documentos pro corretor antigo"], history=PERGUNTA_1, llm=ia)

    assert turno.handoff is None
    assert turno.baloes == roteiro.explicacao()


def test_documentos_no_passado_fora_da_pergunta_1_passam():
    turno = respond(["mandei meus documentos"], history=JA_CONVERSANDO, llm=IAFalsa("não deveria"))

    assert turno.handoff is HandoffReason.DOCUMENTS



# --- Conversa longa: o corte do histórico não esconde o começo ---------------------


def _conversa_longa():
    """Abertura, pergunta de valor antes dela, explicação e mais de 30 mensagens depois."""
    inicio = [
        *VALOR_ANTES_DA_ABERTURA,
        Registro("lead", "pode sim"),
        Registro("agente", PERGUNTA_1_DA_IA),
        Registro("lead", "primeiro contato"),
        *(Registro("agente", b) for b in roteiro.explicacao()),
    ]
    depois = [Registro("lead" if i % 2 == 0 else "agente", f"conversa {i}") for i in range(34)]
    return [*inicio, *depois]


def test_conversa_longa_nao_repete_a_explicacao():
    completo = _conversa_longa()
    cortado = completo[-30:]
    assert not explicacao_enviada(cortado) and explicacao_enviada(completo)
    resposta = "Entendi! É só no seu nome ou vai juntar a renda com mais alguém?"
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "nao"}')), resposta)

    turno = respond(["hã?"], history=cortado, llm=ia, historico_completo=completo)

    assert "já foi enviada" in ia.chamadas[1][-1]["content"]
    assert turno.baloes == [resposta]


def test_conversa_longa_conta_as_perguntas_de_valor_fora_do_corte():
    # Duas perguntas de valor logo depois da explicação, e 34 mensagens depois:
    # o corte de 30 as deixa de fora. Com a conversa inteira, esta é a 3ª.
    inicio = _conversa_longa()[: -34]
    valor = [
        Registro("lead", "quanto fica a parcela?"),
        Registro("agente", PASSO_1),
        Registro("lead", "mas mais ou menos, qual o valor?"),
        Registro("agente", PASSO_2),
    ]
    depois = [Registro("lead" if i % 2 == 0 else "agente", f"conversa {i}") for i in range(34)]
    completo = [*inicio, *valor, *depois]

    cortado, ia_cortado = _insiste_com(["só quero saber o preço"], completo[-30:], None)
    inteiro, ia_inteiro = _insiste_com(["só quero saber o preço"], completo[-30:], completo)

    assert cortado.handoff is None
    assert inteiro.handoff is HandoffReason.INSISTED_ON_PRICE
    assert len(ia_inteiro.chamadas) == 1


def _insiste_com(mensagens, historico, completo):
    ia = IAFalsa(pede(("1", "passar_para_corretora", INSISTIU)), "Depende da análise da Caixa!")
    return respond(mensagens, history=historico, llm=ia, historico_completo=completo), ia


def test_conversa_longa_sem_abertura_no_corte_nao_manda_a_abertura():
    completo = _conversa_longa()
    so_do_lead = [Registro("lead", f"msg {i}") for i in range(31)]

    turno = respond(["oi"], history=so_do_lead[-30:], llm=IAFalsa("Oi! Em que posso ajudar?"), historico_completo=[*completo, *so_do_lead])

    assert turno.baloes == ["Oi! Em que posso ajudar?"]


# --- Trava do período ---------------------------------------------------------

PERGUNTA_5 = "A gente pode fazer a análise on-line, ou você visita o plantão primeiro. O que fica melhor pra você?"
PERGUNTA_DO_PERIODO = "Fica melhor pra você de manhã, à tarde ou à noite?"
DEPOIS_DA_PERGUNTA_5 = [Registro("lead", "sou registrada"), Registro("agente", PERGUNTA_5)]


def _consulta_plantao(mensagem, historico, **extras):
    """O resultado que a IA recebe de consultar_horarios_plantao, com um período qualquer."""
    ia = IAFalsa(pede(("1", "consultar_horarios_plantao", '{"periodo": "tarde"}')), PERGUNTA_DO_PERIODO)
    turno = respond([mensagem], history=historico, llm=ia, **extras)
    assert turno.handoff is None
    return json.loads(ia.chamadas[1][-1]["content"])


@pytest.mark.parametrize(
    "mensagem",
    ["prefiro visitar no sábado", "boa tarde, prefiro visitar com minha esposa", "Boa noite! quero visitar o de Interlagos"],
)
def test_plantao_sem_periodo_volta_erro_para_a_ia(mensagem, capsys):
    assert _consulta_plantao(mensagem, DEPOIS_DA_PERGUNTA_5) == {
        "erro": "o lead ainda não disse o período: pergunte se prefere manhã, tarde ou noite"
    }
    log = capsys.readouterr().out
    assert "Plantão: consulta recusada" in log
    assert "visitar" not in log


def test_plantao_com_o_periodo_dito_antes_da_abertura():
    historico = [
        Registro("lead", "quero visitar de manhã"),
        *(Registro("agente", b) for b in roteiro.abertura(None, datetime(2026, 12, 22, 15, tzinfo=SAO_PAULO))),
    ]
    assert _consulta_plantao("pode sim", historico)["encontrou"] is True


def test_plantao_com_o_periodo_fora_do_corte_do_historico():
    completo = [Registro("lead", "só posso depois do trabalho"), *DEPOIS_DA_PERGUNTA_5]
    resultado = _consulta_plantao("prefiro visitar", DEPOIS_DA_PERGUNTA_5, historico_completo=completo)
    assert resultado["encontrou"] is True


@pytest.mark.parametrize("resposta", ["tanto faz", "você que sabe", "sábado"])
def test_plantao_depois_da_pergunta_do_periodo_vale_qualquer_resposta(resposta):
    historico = [
        *DEPOIS_DA_PERGUNTA_5,
        Registro("lead", "prefiro visitar"),
        Registro("agente", PERGUNTA_DO_PERIODO),
        Registro("agente", "Assim já vejo aqui pra você 😊"),
    ]
    assert "erro" not in _consulta_plantao(resposta, historico)


def test_plantao_com_o_periodo_perguntado_so_la_atras_volta_erro():
    historico = [
        Registro("agente", PERGUNTA_DO_PERIODO),
        Registro("lead", "antes me explica uma coisa"),
        Registro("agente", PERGUNTA_5),
    ]
    assert "erro" in _consulta_plantao("prefiro visitar", historico)


def test_plantao_depois_de_tanto_faz_consulta_os_locais_de_novo():
    # Sem isto, "o primeiro" voltaria para a pergunta do período, já respondida.
    historico = [
        Registro("agente", PERGUNTA_DO_PERIODO),
        Registro("lead", "tanto faz"),
        Registro("agente", "Perfeito! Tenho amanhã às 9h ou às 11h. Qual fica melhor?"),
    ]
    assert _consulta_plantao("o primeiro", historico)["encontrou"] is True


def test_plantao_para_dizer_o_endereco_nao_precisa_do_periodo():
    assert _consulta_plantao("onde fica o plantão?", DEPOIS_DA_PERGUNTA_5)["locais_prioritarios"]


# --- Ficha completada pelo código ---------------------------------------------


def test_ficha_completada_quando_a_ia_nao_registra():
    turno = respond(["só no meu nome e sou registrada"], history=JA_CONVERSANDO, llm=IAFalsa(PERGUNTA_5))

    assert turno.lead == {"composicao_renda": "individual", "vinculo": "clt"}
    assert turno.text == PERGUNTA_5


def test_ficha_o_que_a_ia_registra_vence():
    ia = IAFalsa(pede(("1", "registrar_lead", '{"vinculo": "servidor_publico", "renda_bruta": 3000}'), conteudo="Tá joia!"))

    turno = respond(["só no meu nome e sou registrada"], history=JA_CONVERSANDO, llm=ia)

    assert turno.lead == {"composicao_renda": "individual", "vinculo": "servidor_publico", "renda_bruta": 3000}


def test_ficha_completada_tambem_na_abertura_e_na_passagem():
    # Esses turnos não chamam a IA, e a mensagem não volta como nova depois.
    assert respond(["Oi, sou autônoma"], llm=IAFalsa()).lead == {"vinculo": "autonomo"}
    assert respond(["sou CLT, segue meu RG"], history=JA_CONVERSANDO, llm=IAFalsa()).lead == {"vinculo": "clt"}


def test_ficha_sem_nada_inequivoco_fica_sem_dados():
    assert respond(["meu marido é registrado"], history=JA_CONVERSANDO, llm=IAFalsa()).lead is None


# --- Pedido de visita ---------------------------------------------------------

ABERTURA_ENVIADA = [
    Registro("lead", "Oi, vi o anúncio"),
    *(Registro("agente", b) for b in roteiro.abertura(None, datetime(2026, 12, 22, 15, tzinfo=SAO_PAULO))),
]


@pytest.mark.parametrize("historico", [ABERTURA_ENVIADA, PERGUNTA_1, DEPOIS_DA_PERGUNTA_5])
def test_pedido_de_visita_recebe_a_pergunta_do_periodo_sem_a_ia(historico, capsys):
    ia = IAFalsa()

    turno = respond(["quero visitar o plantão mesmo"], history=historico, llm=ia)

    assert ia.chamadas == []
    assert turno.baloes == [ATALHO] and turno.text == ATALHO
    assert turno.handoff is None and turno.lead is None
    log = capsys.readouterr().out
    assert "Visita: pedido direto" in log and "plantão mesmo" not in log


def test_texto_do_atalho_passa_nas_travas_e_abre_o_periodo():
    assert check_outbound(ATALHO).allowed
    # Com ele no histórico, o atalho não repete e a consulta ao plantão vale.
    assert ferramentas.pergunta_o_periodo(ATALHO)


def test_pedido_de_visita_antes_da_abertura_recebe_a_abertura():
    turno = respond(["quero visitar"], llm=IAFalsa(), momento=datetime(2026, 12, 22, 15, tzinfo=SAO_PAULO))
    assert "Podemos conversar por aqui?" in turno.text


def test_gatilho_de_passagem_vence_o_atalho():
    turno = respond(["quero visitar", "tô com o nome sujo"], history=ABERTURA_ENVIADA, llm=IAFalsa())
    assert turno.handoff is HandoffReason.NAME_RESTRICTION


@pytest.mark.parametrize(
    "meio",
    [
        [Registro("lead", "só posso de manhã"), Registro("agente", "Tá joia!")],
        [Registro("agente", ATALHO), Registro("lead", "antes me explica"), Registro("agente", PERGUNTA_5)],
        [Registro("agente", "Tenho amanhã às 9h ou às 11h. Qual fica melhor?")],
        [Registro("corretora", "Consigo te receber às 16h")],
    ],
)
def test_visita_ja_em_andamento_vai_para_a_ia(meio):
    ia = IAFalsa("Tá joia!")
    respond(["quero visitar"], history=[*ABERTURA_ENVIADA, *meio], llm=ia)
    assert len(ia.chamadas) == 1


def test_periodo_perguntado_fora_do_corte_do_historico_vai_para_a_ia():
    completo = [*ABERTURA_ENVIADA, Registro("agente", ATALHO), *DEPOIS_DA_PERGUNTA_5]
    ia = IAFalsa("Tá joia!")
    respond(["quero visitar"], history=DEPOIS_DA_PERGUNTA_5, llm=ia, historico_completo=completo)
    assert len(ia.chamadas) == 1


def test_explicar_programa_recusado_para_quem_pede_a_visita(capsys):
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "nao"}')), ATALHO)

    turno = respond(["quero visitar, onde fica?"], history=PERGUNTA_1, llm=ia)

    assert "siga a seção Visita" in ia.chamadas[1][-1]["content"]
    assert turno.baloes == [ATALHO]
    assert turno.lead is None
    assert "Explicação: recusada" in capsys.readouterr().out


def test_explicar_programa_nao_disse_manda_a_explicacao_sem_anotar():
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "nao_disse"}')))

    turno = respond(["me explica como funciona"], history=PERGUNTA_1, llm=ia)

    assert turno.baloes == roteiro.explicacao()
    assert turno.lead is None


def test_pergunta_3_da_ia_para_quem_pede_a_visita_vira_a_do_periodo():
    ia = IAFalsa("Fica em Interlagos!\n\nHoje o seu interesse é apenas em seu nome?")

    turno = respond(["quero visitar, onde fica?"], history=ABERTURA_ENVIADA, llm=ia)

    # Perguntar onde fica libera a consulta, mas o período segue sem resposta.
    assert turno.baloes == ["Fica em Interlagos!", ATALHO]


def test_pergunta_3_com_o_periodo_ja_dito_nao_pergunta_de_novo():
    ia = IAFalsa("Tá joia!\n\nHoje o seu interesse é apenas em seu nome?")

    turno = respond(["quero visitar de manhã"], history=ABERTURA_ENVIADA, llm=ia)

    assert turno.baloes == ["Tá joia!"]


# --- Visita em etapas -----------------------------------------------------------


def test_teste_real_da_visita_de_noite(monkeypatch):
    """ "de noite" traz só os horários; "19h" não passa a conversa com um plantão inventado."""
    monkeypatch.setattr(ferramentas, "agora", lambda: datetime(2026, 12, 27, 10, tzinfo=SAO_PAULO))
    historico = [*ABERTURA_ENVIADA, Registro("lead", "quero visitar o plantão"), Registro("agente", ATALHO)]
    ia = IAFalsa(pede(("1", "consultar_horarios_plantao", '{"periodo": "noite"}')), "Tenho às 19h ou às 19h30?")

    respond(["de noite"], history=historico, llm=ia)

    resultado = ia.chamadas[1][-1]["content"]
    assert json.loads(resultado)["horarios"] == ["19h", "19h30"]
    assert "CEP" not in resultado and "Guarapiranga" not in resultado

    historico += [
        Registro("lead", "de noite"),
        Registro(
            "agente",
            "Tenho segunda-feira, 28/12, às 19h ou às 19h30.\n\nGuarapiranga: Rua José Rafaeli, 100, CEP 04763-280\n"
            "Guido Caloi: Av. Guido Caloi, 1002, CEP 05802-140\n\nQual plantão fica melhor?",
        ),
    ]
    inventado = '{"motivo": "visita_escolhida", "dia": "Segunda-feira, 28/12", "horario": "19h", "local": "Guarapiranga"}'
    ia = IAFalsa(
        pede(("1", "passar_para_corretora", inventado)),
        pede(("2", "consultar_horarios_plantao", '{"periodo": "noite"}')),
        "Qual plantão fica melhor?",
    )

    turno = respond(["19h"], history=historico, llm=ia)

    assert turno.handoff is None
    assert "ainda não escolheu o plantão" in ia.chamadas[1][-1]["content"]
    locais = json.loads(ia.chamadas[2][-1]["content"])["locais_prioritarios"]
    assert [l["local"] for l in locais] == ["Guarapiranga", "Guido Caloi"]


# --- Lista montada pelo código e texto quebrado ----------------------------------

CONSULTA_CLT = '{"tipo_renda": "CLT"}'
QUEBRADO = "RG\u200b\n\n...\n\n... Oops! ... … …"
OUTROS_QUEBRADOS = ["... Eita! ... … …", "— — sim — —", "?!?! ok ?!?!", "Certo\n\n---", "** ** a ** **", ".,;.,; RG .,;"]


@pytest.mark.parametrize("cola", ["\n\n", "\n", ""])
def test_teste_real_da_lista_colada_em_texto_quebrado(cola, capsys):
    lista = consultar_documentos("CLT")["lista"]
    ia = IAFalsa(
        pede(("1", "registrar_lead", '{"vinculo": "clt"}'), ("2", "consultar_documentos", CONSULTA_CLT)),
        f"{QUEBRADO}{cola}{lista}",
    )

    turno = respond(["meu cpf é 529.982.247-25 pode consultar?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is None
    assert turno.baloes == [f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]
    assert len(turno.baloes[0].splitlines()) == 1 + 8
    # A etapa da lista já limpou: não conta como quebrado, sem nova chamada.
    assert len(ia.chamadas) == 2
    assert "Oops" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "argumentos",
    [
        {"tipo_renda": "CLT"},
        {"tipo_renda": "Autonomo"},
        {"tipo_renda": "CLT", "tipo_renda_outra_pessoa": "Autonomo"},
    ],
    ids=["clt", "autonomo", "casal"],
)
def test_lista_inteira_num_balao_so_para_cada_tipo(argumentos):
    lista = consultar_documentos(**argumentos)["lista"]
    pela_metade = "\n\n".join(["Perfeito!", "Tá joia!", *lista.splitlines()[:3]])
    ia = IAFalsa(pede(("1", "consultar_documentos", json.dumps(argumentos))), pela_metade)

    turno = respond(["quero fazer on-line"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == [f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]


@pytest.mark.parametrize(
    "antes, resposta",
    [
        ("Pode juntar sim, até com amigo 😊", "Pode juntar sim, até com amigo 😊"),
        ("Sim, pode mandar os documentos por aqui!", "Sim, pode mandar os documentos por aqui!"),
        ("Fica na Av. Guido Caloi, 1002.\n\nah! ... …", "Fica na Av. Guido Caloi, 1002."),
        ("Pode juntar sim.\n\nÉ sem custo.\n\nTá joia!", "Pode juntar sim.\nÉ sem custo.\nTá joia!"),
    ],
)
def test_resposta_a_pergunta_do_lead_fica_antes_da_lista(antes, resposta):
    lista = consultar_documentos("CLT")["lista"]
    ia = IAFalsa(pede(("1", "consultar_documentos", CONSULTA_CLT)), f"{antes}\n\n{lista}")

    turno = respond(["quero on-line. posso juntar com um amigo?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == [resposta, f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]


@pytest.mark.parametrize("antes", ["RG", "Carteira de", "Os documentos que você", "Maravilha!", "..."])
def test_pedaco_antes_da_lista_sai(antes):
    lista = consultar_documentos("CLT")["lista"].splitlines()
    assert montar_lista("\n\n".join([antes, *lista]), lista)[0].startswith(ABERTURA_DA_LISTA)


def test_so_um_pedaco_de_item_vira_a_lista():
    lista = consultar_documentos("CLT")["lista"].splitlines()
    assert montar_lista("RG\n\n...", lista) == ["\n".join([ABERTURA_DA_LISTA, *lista]), FECHAMENTO_DA_LISTA]


def test_trava_de_preco_vale_para_o_texto_antes_da_lista():
    lista = consultar_documentos("CLT")["lista"]
    ia = IAFalsa(pede(("1", "consultar_documentos", CONSULTA_CLT)), f"A parcela fica em 800 por mês.\n\n{lista}")

    assert respond(["quero on-line"], history=JA_CONVERSANDO, llm=ia).handoff is HandoffReason.BLOCKED_DRAFT


@pytest.mark.parametrize("quebrado", OUTROS_QUEBRADOS)
def test_texto_quebrado_se_corrige_na_segunda_chamada(quebrado, capsys):
    ia = IAFalsa(pede(("1", "consultar_regioes", "{}")), quebrado, "Temos sim em Interlagos!")

    turno = respond(["tem em Interlagos?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.handoff is None
    assert turno.baloes == ["Temos sim em Interlagos!"]
    # As ferramentas não rodam de novo: mesma conversa, com o resultado delas, e "none".
    assert (turno.ferramentas, ia.escolhas) == (["consultar_regioes"], ["auto", "auto", "none"])
    assert ia.chamadas[2] == ia.chamadas[1]
    log = capsys.readouterr().out
    assert "texto quebrado, a IA é chamada mais uma vez" in log and quebrado not in log


@pytest.mark.parametrize("segunda", ["...", "", pede(("2", "consultar_regioes", "{}"))], ids=["quebrada", "vazia", "so_ferramenta"])
def test_texto_quebrado_duas_vezes_passa_a_conversa(segunda, capsys):
    ia = IAFalsa("Tá joia\n\n... …", segunda)

    turno = respond(["tem em Interlagos?"], history=JA_CONVERSANDO, llm=ia)

    assert len(ia.chamadas) == 2
    assert (turno.handoff, turno.rule) == (HandoffReason.BLOCKED_DRAFT, "texto_quebrado")
    assert turno.baloes == ponte(HandoffReason.BLOCKED_DRAFT)
    assert turno.ferramentas == []
    assert "Tá joia" not in capsys.readouterr().out


def test_texto_so_com_invisiveis_conta_como_quebrado():
    turno = respond(["oi"], history=JA_CONVERSANDO, llm=IAFalsa("\u200b", "Me conta: já visitou?"))
    assert turno.baloes == ["Me conta: já visitou?"]


@pytest.mark.parametrize("segunda, antes", [("Temos sim!", ["Temos sim!"]), ("", [])])
def test_texto_quebrado_junto_da_explicacao(segunda, antes):
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "nao"}'), conteudo="... ah! ... …"), segunda)

    turno = respond(["é o primeiro. tem na Guido?"], history=PERGUNTA_1, llm=ia)

    assert turno.baloes == [*antes, *roteiro.explicacao()]
    # O texto quebrado não volta para a IA continuar dele.
    assert all("ah!" not in (m["content"] or "") for m in ia.chamadas[1])
    assert turno.lead == {"contato_anterior": False, "estagio": "primeiro_contato"}


def test_texto_quebrado_duas_vezes_junto_da_explicacao_passa_a_conversa():
    ia = IAFalsa(pede(("1", "explicar_programa", '{"contato_anterior": "nao"}'), conteudo="..."), "… …")

    turno = respond(["é o primeiro"], history=PERGUNTA_1, llm=ia)

    assert (turno.handoff, turno.rule) == (HandoffReason.BLOCKED_DRAFT, "texto_quebrado")


@pytest.mark.parametrize("resposta", ["Perfeito!", "Tá joia 😊", "Hmm... entendi", "Ok", "Ok...", "😊", "11h então!", "Oops, me confundi! Pode sim."])
def test_resposta_curta_normal_sai_sem_nova_chamada(resposta):
    ia = IAFalsa(resposta)

    turno = respond(["pode ser"], history=JA_CONVERSANDO, llm=ia)

    assert (turno.text, turno.handoff, len(ia.chamadas)) == (resposta, None, 1)


# --- Resposta da IA depois da lista ------------------------------------------------


@pytest.mark.parametrize(
    "depois, resposta",
    [
        ("Pode juntar com amigo sim 😊\n\nConsegue me mandar por aqui mesmo?", "Pode juntar com amigo sim 😊"),
        ("Pode juntar com amigo sim! Consegue me mandar por aqui?", "Pode juntar com amigo sim!"),
        ("Pode juntar com amigo sim 😊 Prefere on-line ou visita?", "Pode juntar com amigo sim 😊"),
        ("Pode juntar com amigo sim\n\nPrefere on-line ou visita?", "Pode juntar com amigo sim"),
        ("O plantão fica na Av. Guido Caloi, 1002.", "O plantão fica na Av. Guido Caloi, 1002."),
        ("Comprovante de endereço pode ser conta de luz, sim!", "Comprovante de endereço pode ser conta de luz, sim!"),
    ],
)
def test_resposta_depois_da_lista_vai_para_antes_dela(depois, resposta):
    lista = consultar_documentos("CLT")["lista"]
    ia = IAFalsa(pede(("1", "consultar_documentos", CONSULTA_CLT)), f"{ABERTURA_DA_LISTA}\n{lista}\n\n{depois}")

    turno = respond(["quero on-line. posso juntar com um amigo?"], history=JA_CONVERSANDO, llm=ia)

    assert turno.baloes == [resposta, f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]
    assert len(ia.chamadas) == 2


@pytest.mark.parametrize(
    "depois",
    [
        "\n\nConsegue me mandar por aqui mesmo?",
        "\n\nPrefere a análise on-line ou marcar uma visita?",
        "\n\nPerfeito!",
        "\n\n... … ah ...",
        "\n\nAssim que você",
        # Documento inventado, grudado na lista.
        "\nComprovante de renda do cônjuge",
    ],
)
def test_pergunta_e_sobra_depois_da_lista_saem(depois):
    lista = consultar_documentos("CLT")["lista"]
    assert montar_lista(lista + depois, lista.splitlines()) == [f"{ABERTURA_DA_LISTA}\n{lista}", FECHAMENTO_DA_LISTA]


def test_resposta_antes_e_depois_da_lista_num_balao_so():
    lista = consultar_documentos("CLT")["lista"]
    texto = f"A análise é gratuita.\n\n{lista}\n\nPode juntar com amigo sim.\n\nA análise é gratuita."

    assert montar_lista(texto, lista.splitlines())[0] == "A análise é gratuita.\nPode juntar com amigo sim."


def test_frase_que_comeca_por_um_documento_sem_lista_nao_vira_lista():
    lista = consultar_documentos("CLT")["lista"].splitlines()
    assert montar_lista("Comprovante de endereço pode ser conta de luz, sim!", lista) is None


def test_trava_de_preco_vale_para_o_texto_depois_da_lista():
    lista = consultar_documentos("CLT")["lista"]
    ia = IAFalsa(pede(("1", "consultar_documentos", CONSULTA_CLT)), f"{lista}\n\nA parcela fica em 800 por mês.")

    turno = respond(["quero on-line. quanto é a parcela?"], history=JA_CONVERSANDO, llm=ia)

    assert (turno.handoff, turno.rule) == (HandoffReason.BLOCKED_DRAFT, "installment_amount")
