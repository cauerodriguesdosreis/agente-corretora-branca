"""Ferramentas da IA: o que cada consulta devolve e o que nunca devolve."""

import json
import shutil
from datetime import date, datetime

import pytest

from app import ferramentas, fonte_dados
from app.escolha import EscolhaDaVisita
from app.ferramentas import (
    FERRAMENTAS,
    consultar_documentos,
    consultar_horarios_plantao,
    consultar_regioes,
    executar,
    nao_encontrou,
    dados_do_lead,
    passar_para_corretora,
    pedido_de_passagem,
    registrar_lead,
)
from app.guardrails import SAO_PAULO, check_outbound


@pytest.fixture
def pasta_dados(tmp_path, monkeypatch):
    """Cópia dos CSVs numa pasta temporária, para os testes de validação mexerem nela."""
    for nome in fonte_dados.COLUNAS:
        shutil.copy(fonte_dados.PASTA_DADOS / nome, tmp_path / nome)
    monkeypatch.setattr(fonte_dados, "PASTA_DADOS", tmp_path)
    fonte_dados.limpar_cache()
    yield tmp_path
    fonte_dados.limpar_cache()


# --- consultar_regioes ------------------------------------------------------

TODAS = ["Campo Limpo", "Avenida Guido Caloi", "Interlagos", "Santo Amaro", "Av. Giovanni Gronchi"]


def nomes(resultado):
    return [r["regiao"] for r in resultado.get("regioes") or resultado["regioes_com_lancamento"]]


def test_regioes_sem_filtro_lista_as_cinco_ativas():
    resultado = consultar_regioes()
    assert resultado["encontrou"] is True
    assert nomes(resultado) == TODAS


def test_regioes_ambos_vira_em_algumas_unidades_e_sai_a_referencia_publica():
    (interlagos,) = consultar_regioes("Interlagos")["regioes"]
    assert interlagos == {
        "regiao": "Interlagos",
        "zona_sp": "Zona Sul",
        "dormitorios_disponiveis": "1 e 2",
        "varanda": "em algumas unidades",
        "vaga_de_garagem": "em algumas unidades",
        "referencia_publica": "perto da estação Jurubatuba do trem e do shopping Interlagos",
    }


@pytest.mark.parametrize(
    "regiao, referencia",
    [
        ("Campo Limpo", "perto da estação Campo Limpo do metrô"),
        ("Guido Caloi", "perto da estação Santo Amaro do metrô"),
    ],
)
def test_referencias_publicas_liberadas(regiao, referencia):
    (achada,) = consultar_regioes(regiao)["regioes"]
    assert achada["referencia_publica"] == referencia


@pytest.mark.parametrize("regiao", ["Santo Amaro", "Giovanni Gronchi"])
def test_referencia_vazia_nao_sai(regiao):
    (achada,) = consultar_regioes(regiao)["regioes"]
    assert "referencia_publica" not in achada


@pytest.mark.parametrize(
    "argumentos, esperado",
    [
        ({"regiao": "interlagos"}, ["Interlagos"]),
        ({"regiao": "giovanni gronchi"}, ["Av. Giovanni Gronchi"]),
        ({"regiao": "Avenida Giovanni Gronchi"}, ["Av. Giovanni Gronchi"]),
        ({"regiao": "SANTO AMARO"}, ["Santo Amaro"]),
        ({"regiao": "perto de Interlagos"}, ["Interlagos"]),
        ({"zona_sp": "sul"}, TODAS),
        ({"zona_sp": "Zona Sul"}, TODAS),
        # A IA trocou os campos: o bairro veio em zona_sp.
        ({"zona_sp": "Interlagos"}, ["Interlagos"]),
        ({"regiao": "Zona Sul"}, TODAS),
        ({"regiao": "Interlagos", "zona_sp": "Zona Sul"}, ["Interlagos"]),
        # Zona errada não apaga o bairro que casou.
        ({"regiao": "Interlagos", "zona_sp": "Zona Leste"}, ["Interlagos"]),
    ],
)
def test_regioes_sem_acento_por_trecho_e_com_campos_trocados(argumentos, esperado):
    resultado = consultar_regioes(**argumentos)
    assert resultado["encontrou"] is True
    assert nomes(resultado) == esperado


@pytest.mark.parametrize("argumentos", [{"zona_sp": "Zona Leste"}, {"regiao": "Osasco"}, {"regiao": "a"}])
def test_regiao_sem_lancamento_devolve_todas_as_que_tem(argumentos):
    resultado = consultar_regioes(**argumentos)
    assert resultado["encontrou"] is False
    assert "regioes" not in resultado
    assert nomes(resultado) == TODAS


def test_observacao_interna_nunca_sai():
    for argumentos in ("{}", '{"regiao": "Campo Limpo"}', '{"zona_sp": "Zona Leste"}'):
        resultado = executar("consultar_regioes", argumentos)
        assert "observacao_interna" not in resultado
        # Nem o conteúdo da anotação, por outro nome.
        assert "Horto" not in resultado
        assert "5 minutos" not in resultado


def test_regiao_sem_lancamento_ativo_nao_aparece(pasta_dados):
    arquivo = pasta_dados / "regioes.csv"
    arquivo.write_text(
        arquivo.read_text(encoding="utf-8").replace("Interlagos,Zona Sul,1 e 2,sim", "Interlagos,Zona Sul,1 e 2,não"),
        encoding="utf-8",
    )
    assert "Interlagos" not in nomes(consultar_regioes())
    resultado = consultar_regioes("Interlagos")
    assert resultado["encontrou"] is False
    assert len(resultado["regioes_com_lancamento"]) == 4


# --- consultar_documentos ---------------------------------------------------


# Valem para todo comprador, e não só para quem junta renda.
CERTIDOES = [
    "Certidão de casamento, se for casado no civil",
    "Certidão de casamento com a averbação do divórcio, se for divorciado",
]


def test_documentos_clt_em_texto_pronto_na_ordem_da_planilha():
    assert consultar_documentos("CLT") == {
        "tipo_renda": "CLT",
        "lista": (
            "RG/CPF ou CNH\n"
            "Carteira de Trabalho Digital\n"
            "Dois últimos holerites\n"
            "Extrato do FGTS, se possuir\n"
            "Comprovante de endereço\n"
            "E-mail\n" + "\n".join(CERTIDOES)
        ),
    }


def test_documentos_autonomo_aceita_acento():
    resultado = consultar_documentos("autônomo")
    assert resultado["tipo_renda"] == "Autonomo"
    assert resultado["lista"].splitlines() == [
        "RG/CPF ou CNH",
        "Três últimos extratos bancários",
        "Comprovante de endereço",
        "E-mail",
        *CERTIDOES,
    ]


COMPOSICAO = ["Todos os documentos de cada pessoa que vai juntar a renda"]


@pytest.mark.parametrize("tipo", ferramentas.TIPOS_RENDA)
def test_documentos_de_quem_junta_renda_terminam_com_a_composicao(tipo):
    sozinho = consultar_documentos(tipo)["lista"].splitlines()

    assert consultar_documentos(tipo, "individual")["lista"].splitlines() == sozinho
    assert consultar_documentos(tipo, "Composta")["lista"].splitlines() == [*sozinho, *COMPOSICAO]


def test_casal_clt_e_autonomo_recebe_os_dois_tipos_sem_repetir():
    resultado = consultar_documentos("CLT", tipo_renda_outra_pessoa="autônomo")

    assert resultado["tipo_renda_outra_pessoa"] == "Autonomo"
    # Os do lead primeiro; da outra pessoa, só o que não se repete.
    assert resultado["lista"].splitlines() == [
        *consultar_documentos("CLT")["lista"].splitlines(),
        "Três últimos extratos bancários",
        *COMPOSICAO,
    ]


def test_lead_autonomo_com_parceiro_clt_comeca_pelos_documentos_dele():
    linhas = consultar_documentos("Autonomo", "composta", "CLT")["lista"].splitlines()

    assert linhas == [
        *consultar_documentos("Autonomo")["lista"].splitlines(),
        "Carteira de Trabalho Digital",
        "Dois últimos holerites",
        "Extrato do FGTS, se possuir",
        *COMPOSICAO,
    ]
    assert len(linhas) == len(set(linhas))


def test_outra_pessoa_ja_faz_a_composicao_composta():
    # Mesmo com "individual": quem tem renda de outra pessoa está juntando.
    assert consultar_documentos("CLT", "individual", "CLT")["lista"].splitlines() == [
        *consultar_documentos("CLT")["lista"].splitlines(),
        *COMPOSICAO,
    ]
    assert "tipo_renda_outra_pessoa" not in consultar_documentos("CLT")


def test_tipo_de_renda_da_outra_pessoa_invalido_vira_erro():
    resultado = json.loads(
        executar("consultar_documentos", '{"tipo_renda": "CLT", "tipo_renda_outra_pessoa": "Aposentado"}')
    )
    assert "tipo_renda_outra_pessoa" in resultado["erro"]


def test_casal_misto_passa_pelas_travas():
    assert check_outbound(consultar_documentos("CLT", tipo_renda_outra_pessoa="Autonomo")["lista"]).allowed


def test_documentos_com_composicao_passam_pelas_travas():
    for tipo in ferramentas.TIPOS_RENDA:
        assert check_outbound(consultar_documentos(tipo, "composta")["lista"]).allowed


def test_composicao_invalida_ou_como_tipo_de_renda_vira_erro():
    assert "erro" in json.loads(executar("consultar_documentos", '{"tipo_renda": "CLT", "composicao_renda": "amigo"}'))
    assert "erro" in json.loads(executar("consultar_documentos", '{"tipo_renda": "Composicao"}'))


def test_documentos_tipo_invalido_vira_erro():
    assert "erro" in json.loads(executar("consultar_documentos", '{"tipo_renda": "Aposentado"}'))
    assert "erro" in json.loads(executar("consultar_documentos", "{}"))


# --- consultar_horarios_plantao ---------------------------------------------

LOCAIS = [
    {"local": "Guarapiranga", "endereco": "Rua José Rafaeli, 100, Socorro, São Paulo - SP, CEP 04763-280"},
    {
        "local": "Guido Caloi",
        "endereco": "Av. Guido Caloi, 1002, Jardim São Luís (Santo Amaro), São Paulo - SP, CEP 05802-140",
    },
    {
        "local": "Campo Limpo",
        "endereco": "Estrada do Campo Limpo, 1501, Vila Prel (Horto do Ipê), São Paulo - SP, CEP 05777-001",
    },
    {
        "local": "Interlagos",
        "endereco": "Av. Nossa Sra. do Sabará, 4780, Vila Emir, São Paulo - SP, CEP 04447-011",
    },
]


@pytest.fixture
def relogio(monkeypatch):
    """Troca o relógio das ferramentas: relogio(2026, 12, 16) é aquele dia às 10h em São Paulo."""

    def acertar(ano, mes, dia, hora=10):
        monkeypatch.setattr(ferramentas, "agora", lambda: datetime(ano, mes, dia, hora, tzinfo=SAO_PAULO))

    return acertar


def test_horarios_manha_no_primeiro_dia_depois_de_hoje(relogio):
    relogio(2026, 12, 16)  # quarta
    assert consultar_horarios_plantao("manha") == {
        "encontrou": True,
        "dia": "quinta-feira, 17/12",
        "horarios": ["9h", "11h"],
        "proximo_passo": "diga o dia e os dois horários e pergunte só qual horário fica melhor; "
        "não fale de plantão nem de endereço",
    }


@pytest.mark.parametrize("periodo, horarios", [("tarde", ["14h", "16h"]), ("noite", ["19h", "19h30"])])
def test_horarios_por_periodo(relogio, periodo, horarios):
    relogio(2026, 12, 16)
    resultado = consultar_horarios_plantao(periodo)
    assert resultado["horarios"] == horarios
    assert resultado["dia"] == "quinta-feira, 17/12"


def test_hoje_nunca_e_oferecido(relogio):
    relogio(2026, 12, 16, hora=7)
    assert consultar_horarios_plantao("manha")["dia"] == "quinta-feira, 17/12"


def test_horario_aceita_acento_no_periodo(relogio):
    relogio(2026, 12, 16)
    assert consultar_horarios_plantao("Manhã")["horarios"] == ["9h", "11h"]


def test_pula_domingo(relogio):
    relogio(2026, 12, 19)  # sábado
    assert consultar_horarios_plantao("manha")["dia"] == "segunda-feira, 21/12"


def test_sabado_de_manha_sim_a_tarde_so_combinando(relogio):
    relogio(2026, 12, 16)
    assert consultar_horarios_plantao("manha", "Sábado")["dia"] == "sábado, 19/12"
    # Sábado à tarde é "Apenas combinando": com o dia pedido, não acha.
    assert consultar_horarios_plantao("tarde", "sabado")["encontrou"] is False


def test_sexta_a_tarde_pula_o_fim_de_semana(relogio):
    relogio(2026, 12, 11)  # sexta
    # Sábado à tarde é só combinando e domingo não tem plantão.
    assert consultar_horarios_plantao("tarde")["dia"] == "segunda-feira, 14/12"


def test_aceita_dia_com_feira(relogio):
    relogio(2026, 12, 16)
    assert consultar_horarios_plantao("tarde", "segunda-feira")["dia"] == "segunda-feira, 21/12"


def test_pula_natal_e_ano_novo(relogio):
    relogio(2026, 12, 24)  # quinta; 25/12 é sexta
    assert consultar_horarios_plantao("manha")["dia"] == "sábado, 26/12"
    relogio(2026, 12, 31)  # quinta; 01/01 é sexta
    assert consultar_horarios_plantao("tarde")["dia"] == "segunda-feira, 04/01"
    relogio(2026, 12, 16)
    assert consultar_horarios_plantao("manha", "Sexta")["dia"] == "sexta-feira, 18/12"
    relogio(2026, 12, 19)
    # Próxima sexta é 25/12: vai para a seguinte, também feriado (01/01), e depois 08/01.
    assert consultar_horarios_plantao("manha", "Sexta")["dia"] == "sexta-feira, 08/01"


@pytest.mark.parametrize("periodo", ["manha", "tarde"])
@pytest.mark.parametrize("vespera, dia", [((12, 23), "quinta-feira, 24/12"), ((12, 30), "quinta-feira, 31/12")])
def test_vesperas_tem_manha_e_tarde(relogio, periodo, vespera, dia):
    relogio(2026, *vespera)
    assert consultar_horarios_plantao(periodo)["dia"] == dia


@pytest.mark.parametrize(
    "vespera, proximo",
    [
        # 24/12 à noite não; 25/12 é feriado; sábado à noite é só combinando; domingo não tem.
        ((12, 23), "segunda-feira, 28/12"),
        # 31/12 à noite não; 01/01 é feriado; depois o mesmo fim de semana.
        ((12, 30), "segunda-feira, 04/01"),
    ],
)
def test_vesperas_a_noite_passa_para_o_proximo_dia(relogio, vespera, proximo):
    relogio(2026, *vespera)
    assert consultar_horarios_plantao("noite")["dia"] == proximo


@pytest.mark.parametrize("lugar", LOCAIS, ids=lambda l: l["local"])
def test_endereco_passa_pelas_travas_e_o_local_vale_na_visita(lugar):
    # Número da rua e CEP não podem parecer preço para o check_outbound.
    assert check_outbound(f"Perfeito, 11h então! Fica na {lugar['endereco']}").allowed
    assert _visita_escolhida(local=lugar["local"])["local"] == lugar["local"]


def test_plantao_sem_endereco_derruba_a_subida(pasta_dados):
    arquivo = pasta_dados / "enderecos_plantao.csv"
    linhas = [l for l in arquivo.read_text(encoding="utf-8").splitlines() if not l.startswith("Interlagos")]
    arquivo.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="sem endereço de: Interlagos"):
        fonte_dados.carregar_dados()


def test_dia_inativo_nao_e_oferecido(pasta_dados, relogio):
    arquivo = pasta_dados / "agenda_plantao.csv"
    linhas = arquivo.read_text(encoding="utf-8").splitlines()
    linhas = [l.removesuffix(",sim") + ",não" if l.startswith("Quinta") else l for l in linhas]
    arquivo.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    relogio(2026, 12, 16)
    assert consultar_horarios_plantao("manha")["dia"] == "sexta-feira, 18/12"
    assert consultar_horarios_plantao("manha", "Quinta")["encontrou"] is False


def _hora(texto):
    """ "19h30" -> 19.5; "9h" -> 9.0."""
    horas, _, minutos = texto.partition("h")
    return int(horas) + int(minutos or 0) / 60


@pytest.mark.parametrize("periodo", ferramentas.PERIODOS)
def test_horarios_cabem_na_janela_da_planilha(periodo):
    coluna = {"manha": "horario_manha", "tarde": "horario_tarde", "noite": "horario_noite"}[periodo]
    for linha in fonte_dados.carregar_dados()["agenda_plantao.csv"]:
        janela = linha[coluna]
        if "às" not in janela:
            continue  # "Apenas combinando": a ferramenta não oferece
        inicio, fim = (_hora(p.strip()) for p in janela.split("às"))
        for horario in ferramentas.HORARIOS_POR_PERIODO[periodo]:
            assert inicio <= _hora(horario) < fim, f"{horario} fora de {janela} ({linha['dia_semana']})"


@pytest.mark.parametrize("argumentos", ["{}", '{"periodo": "madrugada"}', '{"periodo": "manha", "dia_semana": "feriado"}'])
def test_horarios_periodo_obrigatorio_e_valido(argumentos):
    assert set(json.loads(executar("consultar_horarios_plantao", argumentos))) == {"erro"}


# --- executar ---------------------------------------------------------------


def test_executar_devolve_json():
    assert json.loads(executar("consultar_documentos", '{"tipo_renda": "CLT"}'))["tipo_renda"] == "CLT"


@pytest.mark.parametrize("argumentos", [None, "", "null", "{}"])
def test_executar_sem_argumentos(argumentos):
    assert len(json.loads(executar("consultar_regioes", argumentos))["regioes"]) == 5


def test_nao_encontrou():
    assert nao_encontrou(executar("consultar_regioes", '{"zona_sp": "Zona Leste"}'))
    assert not nao_encontrou(executar("consultar_regioes", '{"zona_sp": "Zona Sul"}'))
    assert not nao_encontrou(executar("apagar_tudo", "{}"))
    assert not nao_encontrou("não é json")


@pytest.mark.parametrize(
    "nome, argumentos",
    [
        ("apagar_tudo", "{}"),
        ("consultar_regioes", "{nao é json"),
        ("consultar_regioes", "[1, 2]"),
        ("consultar_regioes", '{"cidade": "Osasco"}'),
        ("consultar_regioes", '{"zona_sp": 5}'),
        ("consultar_horarios_plantao", '{"periodo": "manha", "dia_semana": "feriado"}'),
    ],
)
def test_executar_nunca_levanta_excecao(nome, argumentos):
    assert set(json.loads(executar(nome, argumentos))) == {"erro"}


# --- passar_para_corretora -------------------------------------------------------


def _visita_escolhida(dia="segunda-feira, 14/12", horario="11h", local="Interlagos", escolhido=None):
    """passar_para_corretora com o lead já tendo escolhido 11h e o local, na segunda, 14/12."""
    from unittest.mock import patch

    visita = escolhido or EscolhaDaVisita(dias=(date(2026, 12, 14),), horario="11h", local=local)
    with patch.object(ferramentas, "agora", lambda: datetime(2026, 12, 11, 10, tzinfo=SAO_PAULO)):
        return passar_para_corretora("visita_escolhida", dia, horario, local, visita=visita)


@pytest.mark.parametrize("motivo", ["insistiu_em_valor", "irritado"])
def test_passagem_sem_visita_so_precisa_do_motivo(motivo):
    assert passar_para_corretora(motivo) == {"passagem": motivo}


def test_sem_horario_leva_a_preferencia_do_lead():
    resultado = passar_para_corretora("sem_horario", preferencia="  sábado   de manhã. ")

    assert resultado == {"passagem": "sem_horario", "preferencia": "sábado de manhã"}


@pytest.mark.parametrize(
    "argumentos, erro",
    [
        ({}, "falta preferencia"),
        ({"preferencia": "  "}, "falta preferencia"),
        ({"preferencia": "sábado de manhã " * 5}, "curta"),
        ({"preferencia": "sábado {dia}"}, "curta"),
    ],
)
def test_sem_horario_sem_preferencia_volta_erro_para_a_ia(argumentos, erro):
    resultado = json.loads(executar("passar_para_corretora", json.dumps({"motivo": "sem_horario", **argumentos})))

    assert erro in resultado["erro"]


def test_visita_escolhida_devolve_o_que_vai_na_ponte():
    esperado = {"passagem": "visita_escolhida", "dia": "segunda-feira, 14/12", "horario": "11h", "local": "Interlagos"}
    escolhido = EscolhaDaVisita(dias=(date(2026, 12, 14),), horario="11h", local="Interlagos")

    assert _visita_escolhida("SEGUNDA-FEIRA, 14/12", "11H", "interlagos", escolhido) == esperado
    assert _visita_escolhida("Segunda", "11:00", "Interlagos", escolhido) == esperado
    # O lead já escolheu tudo: o que a IA esqueceu, o código põe.
    assert _visita_escolhida(None, None, None, escolhido) == esperado


SEGUNDA = date(2026, 12, 14)


@pytest.mark.parametrize(
    "argumentos, escolhido, erro",
    [
        ({}, EscolhaDaVisita(), "ainda não escolheu o horário"),
        ({}, EscolhaDaVisita(dias=(SEGUNDA,), horarios_oferecidos=("9h", "11h")), "qual horário fica melhor: 9h ou 11h"),
        ({}, EscolhaDaVisita(dias=(SEGUNDA,), horario="11h"), "ainda não escolheu o plantão"),
        ({}, EscolhaDaVisita(horario="11h", local="Interlagos"), "o dia ainda não foi dito"),
        ({"horario": "9h"}, None, "o horário que o lead escolheu é 11h"),
        ({"local": "Guarapiranga"}, EscolhaDaVisita(dias=(SEGUNDA,), horario="11h", local="Interlagos"), "escolheu é Interlagos"),
        ({"dia": "terça-feira, 15/12"}, None, "um que você ofereceu: segunda-feira, 14/12"),
        ({"dia": "dia 15, R$ 200 mil"}, None, "um que você ofereceu"),
        ({"dia": None}, EscolhaDaVisita(dias=(SEGUNDA, date(2026, 12, 15)), horario="11h", local="Interlagos"), "qual dia"),
        # Sábado à noite não tem plantão, mesmo que a IA tenha oferecido.
        ({"dia": None, "horario": None}, EscolhaDaVisita(dias=(date(2026, 12, 12),), horario="19h", local="Interlagos"), "não há esse"),
    ],
)
def test_visita_sem_a_escolha_do_lead_volta_erro_para_a_ia(argumentos, escolhido, erro):
    with pytest.raises(ValueError, match=erro):
        _visita_escolhida(**argumentos, escolhido=escolhido)


def test_a_ia_nao_manda_o_estado_da_visita():
    argumentos = '{"motivo": "visita_escolhida", "visita": {"horario": "11h"}}'
    assert "argumentos inválidos" in json.loads(executar("passar_para_corretora", argumentos))["erro"]


def test_motivo_desconhecido_volta_erro():
    assert "motivo deve ser" in json.loads(executar("passar_para_corretora", '{"motivo": "cansou"}'))["erro"]


def test_pedido_de_passagem_so_com_resultado_valido():
    ok = executar("passar_para_corretora", '{"motivo": "irritado"}')
    erro = executar("passar_para_corretora", '{"motivo": "visita_escolhida"}')

    assert pedido_de_passagem("passar_para_corretora", ok) == {"passagem": "irritado"}
    assert pedido_de_passagem("passar_para_corretora", erro) is None
    assert pedido_de_passagem("consultar_regioes", ok) is None


# --- registrar_lead -----------------------------------------------------------------


def test_registrar_lead_devolve_so_os_campos_enviados_ja_normalizados():
    resultado = registrar_lead(vinculo="CLT", renda_bruta=3500, regiao_atual="  Grajaú  ")

    assert resultado == {"registrado": {"vinculo": "clt", "renda_bruta": 3500.0, "regiao_atual": "Grajaú"}}


def test_registrar_lead_contato_anterior_vira_booleano_e_motivo_sem_cpf():
    assert registrar_lead(contato_anterior="Sim") == {"registrado": {"contato_anterior": True}}
    assert registrar_lead(contato_anterior="não") == {"registrado": {"contato_anterior": False}}
    assert registrar_lead(motivo_contato_anterior="  reprovou   por renda ") == {
        "registrado": {"motivo_contato_anterior": "reprovou por renda", "contato_anterior": True}
    }
    motivo = registrar_lead(motivo_contato_anterior="mandei o cpf 529.982.247-25 e sumiram")
    assert motivo["registrado"]["motivo_contato_anterior"] == "mandei o cpf [CPF removido] e sumiram"


@pytest.mark.parametrize(
    "argumentos, erro",
    [
        ({"contato_anterior": "talvez"}, "sim ou nao"),
        ({"motivo_contato_anterior": "x" * 121}, "curto"),
        ({"motivo_contato_anterior": "reprovou {nome}"}, "curto"),
    ],
)
def test_registrar_lead_contato_anterior_invalido(argumentos, erro):
    with pytest.raises(ValueError, match=erro):
        registrar_lead(**argumentos)


def test_registrar_lead_aceita_as_listas_sem_acento_e_com_espaco():
    resultado = registrar_lead(estagio="Já fez análise", composicao_renda="Composta", vinculo="servidor publico")

    assert resultado["registrado"] == {
        "estagio": "ja_fez_analise",
        "composicao_renda": "composta",
        "vinculo": "servidor_publico",
    }


@pytest.mark.parametrize(
    "argumentos, erro",
    [
        ('{"vinculo": "bolsista"}', "vinculo deve ser um de"),
        ('{"estagio": "quase"}', "estagio deve ser um de"),
        ('{"renda_bruta": "3500"}', "renda_bruta deve ser um número"),
        ('{"renda_bruta": true}', "renda_bruta deve ser um número"),
        ('{"renda_bruta": 0}', "entre 1 e"),
        ('{"renda_bruta": -2000}', "entre 1 e"),
        ('{"renda_bruta": 350000}', "entre 1 e"),
        ('{"renda_bruta": NaN}', "entre 1 e"),
        ('{"regiao_atual": "CPF 12345678900"}', "regiao_atual deve ser"),
        ('{"regiao_interesse": "' + "Zona Sul " * 10 + '"}', "regiao_interesse deve ser"),
        ("{}", "nenhum dado"),
        ('{"regiao_atual": "  "}', "nenhum dado"),
    ],
)
def test_registrar_lead_valor_invalido_volta_erro_para_a_ia(argumentos, erro):
    assert erro in json.loads(executar("registrar_lead", argumentos))["erro"]


@pytest.mark.parametrize("campo", ["cpf", "rg", "documento", "telefone", "status", "motivo_nutricao"])
def test_registrar_lead_nao_tem_campo_de_documento_telefone_nem_status(campo):
    resultado = json.loads(executar("registrar_lead", json.dumps({campo: "x", "vinculo": "clt"})))

    assert resultado == {"erro": "argumentos inválidos para registrar_lead"}


def test_dados_do_lead_so_com_resultado_valido():
    ok = executar("registrar_lead", '{"vinculo": "clt"}')
    erro = executar("registrar_lead", '{"vinculo": "bolsista"}')

    assert dados_do_lead("registrar_lead", ok) == {"vinculo": "clt"}
    assert dados_do_lead("registrar_lead", erro) is None
    assert dados_do_lead("passar_para_corretora", ok) is None


def test_listas_do_registrar_lead_batem_com_o_schema_sql():
    schema = (fonte_dados.PASTA_DADOS.parent.parent / "db" / "schema.sql").read_text(encoding="utf-8")
    for opcoes in (ferramentas.ESTAGIOS, ferramentas.COMPOSICOES_RENDA, ferramentas.VINCULOS):
        assert ", ".join(f"'{o}'" for o in opcoes) in schema
    assert f"renda_bruta <= {ferramentas.MAX_RENDA_BRUTA}" in schema


def test_schemas_batem_com_as_funcoes():
    nomes = [f["function"]["name"] for f in FERRAMENTAS]
    assert nomes == [
        "consultar_regioes",
        "consultar_documentos",
        "consultar_horarios_plantao",
        "passar_para_corretora",
        "registrar_lead",
        "explicar_programa",
    ]
    for ferramenta in FERRAMENTAS:
        assert ferramenta["type"] == "function"
        assert ferramenta["function"]["description"]
        assert ferramenta["function"]["parameters"]["type"] == "object"


# --- carregar_dados (subida) ------------------------------------------------


def test_csv_ausente_derruba_a_subida(pasta_dados):
    (pasta_dados / "documentos.csv").unlink()
    with pytest.raises(FileNotFoundError):
        fonte_dados.carregar_dados()


def test_csv_so_com_cabecalho_derruba_a_subida(pasta_dados):
    arquivo = pasta_dados / "regioes.csv"
    arquivo.write_text(arquivo.read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="regioes.csv está vazio"):
        fonte_dados.carregar_dados()


def test_csv_vazio_derruba_a_subida(pasta_dados):
    (pasta_dados / "agenda_plantao.csv").write_text("", encoding="utf-8")
    with pytest.raises(RuntimeError, match="agenda_plantao.csv"):
        fonte_dados.carregar_dados()


def test_csv_sem_coluna_derruba_a_subida(pasta_dados):
    (pasta_dados / "documentos.csv").write_text("tipo_renda,documento\nCLT,RG\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="obrigatorio"):
        fonte_dados.carregar_dados()


def test_parenteses_dos_enderecos_vem_dos_dados():
    assert ferramentas.parenteses_dos_enderecos() == {"(Santo Amaro)", "(Horto do Ipê)"}


def test_linhas_de_documentos_sem_repetir():
    linhas = ferramentas.linhas_de_documentos()
    assert len(linhas) == len(set(linhas))
    assert "Extrato do FGTS, se possuir" in linhas
    assert set(consultar_documentos("CLT")["lista"].splitlines()) <= set(linhas)


@pytest.mark.parametrize(
    "texto, pergunta",
    [
        ("qual o valor do apartamento?", True),
        ("mas mais ou menos quanto fica?", True),
        ("quanto é???", True),
        ("e a PARCELA?", True),
        ("precisa de entrada?", True),
        ("só quero saber o preço", True),
        ("quanto você ganha?", False),
        ("tem em Santo Amaro?", False),
        (None, False),
    ],
)
def test_pergunta_de_valor(texto, pergunta):
    assert ferramentas.pergunta_de_valor(texto) is pergunta


def test_erro_de_insistencia_conta_as_perguntas_e_a_recusa():
    uma, duas = ["qual o valor?"], ["qual o valor?", "quanto fica?"]
    assert "1ª pergunta" in ferramentas.erro_de_insistencia(uma, uma)
    assert "2ª pergunta" in ferramentas.erro_de_insistencia(duas, duas[1:])
    assert ferramentas.erro_de_insistencia([*duas, "e o preço?"], ["e o preço?"]) is None
    recusa = ["não quero fazer análise, quanto fica?"]
    assert ferramentas.erro_de_insistencia([duas[0], *recusa], recusa) is None
    # Recusa na 1ª não basta.
    assert "1ª pergunta" in ferramentas.erro_de_insistencia(recusa, recusa)
    assert "não perguntou valor" in ferramentas.erro_de_insistencia(["oi"], ["oi"])


# --- explicar_programa ----------------------------------------------------------


def test_explicar_programa_primeiro_contato_e_contato_anterior():
    from app.ferramentas import explicar_programa, pedido_de_explicacao

    assert explicar_programa("nao")["registrado"] == {"contato_anterior": False, "estagio": "primeiro_contato"}
    assert explicar_programa("sim")["registrado"] == {"contato_anterior": True}
    assert explicar_programa("sim", "reprovou por renda")["registrado"] == {
        "contato_anterior": True,
        "motivo_contato_anterior": "reprovou por renda",
    }
    # Quem não respondeu à pergunta 1 não ganha contato_anterior nem estagio.
    assert explicar_programa("nao_disse")["registrado"] == {}
    assert explicar_programa("não disse", "qualquer")["registrado"] == {}
    # Sem contato anterior, o motivo não entra.
    assert "motivo_contato_anterior" not in explicar_programa("nao", "qualquer")["registrado"]
    resultado = executar("explicar_programa", '{"contato_anterior": "sim"}')
    assert pedido_de_explicacao("explicar_programa", resultado)
    assert ferramentas.dados_do_lead("explicar_programa", resultado) == {"contato_anterior": True}


@pytest.mark.parametrize("argumentos", ["{}", '{"contato_anterior": "talvez"}', '{"contato_anterior": "sim", "motivo": "' + "x" * 121 + '"}'])
def test_explicar_programa_invalido_volta_erro_para_a_ia(argumentos):
    from app.ferramentas import pedido_de_explicacao

    resultado = executar("explicar_programa", argumentos)
    assert "erro" in json.loads(resultado)
    assert not pedido_de_explicacao("explicar_programa", resultado)


# --- trava do período -------------------------------------------------------------------


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("de manhã", True),
        ("Manhã", True),
        ("à tarde", True),
        ("de noite", True),
        ("19h", True),
        ("às 19h30", True),
        ("pode ser 10:30", True),
        ("19 horas", True),
        ("8 horas da manhã", True),
        ("consigo às 10", True),
        ("depois das 18", True),
        ("depois do trabalho", True),
        ("quando eu sair do serviço", True),
        ("na hora do almoço", True),
        ("qualquer horário", True),
        ("Boa tarde, pode ser de manhã?", True),
        ("Bom dia", False),
        ("boa tarde!", False),
        ("Boa noite, tudo bem?", False),
        ("amanhã", False),
        ("mando mais tarde", False),
        ("vi o anúncio ontem à noite", False),
        ("o retorno é em 24h?", False),
        ("trabalho 8 horas por dia", False),
        ("moro há 2 horas daí", False),
        ("tem horário no sábado?", False),
        ("prefiro visitar primeiro", False),
        ("tanto faz", False),
        (None, False),
    ],
)
def test_fala_de_periodo(texto, esperado):
    assert ferramentas.fala_de_periodo(texto) is esperado


@pytest.mark.parametrize(
    "texto, esperado",
    [
        ("onde fica o plantão?", True),
        ("Onde fica?", True),
        ("onde é", True),
        ("o plantão fica onde?", True),
        ("me passa o endereço", True),
        ("qual o endereço?", True),
        ("me manda a localização", True),
        ("como eu chego aí?", True),
        ("precisa de comprovante de endereço?", False),
        ("meu endereço é rua tal", False),
        ("onde fica o apartamento?", False),
        ("gostei da localização do apartamento", False),
        ("prefiro visitar primeiro", False),
    ],
)
def test_pergunta_onde_fica(texto, esperado):
    assert ferramentas.pergunta_onde_fica(texto) is esperado


@pytest.mark.parametrize(
    "balao, esperado",
    [
        ("Fica melhor pra você de manhã, à tarde ou à noite?", True),
        ("Prefere manhã ou tarde?", True),
        ("Qual período fica melhor pra você?", True),
        ("Temos de manhã, à tarde e à noite. Qual você prefere?", True),
        ("Boa tarde! Você trabalha registrado ou é autônomo?", False),
        ("Temos plantão de manhã e à tarde. Você trabalha registrado?", False),
        ("Tem de manhã, à tarde e à noite.", False),
        ("O que fica melhor pra você?", False),
        (None, False),
    ],
)
def test_pergunta_o_periodo(balao, esperado):
    assert ferramentas.pergunta_o_periodo(balao) is esperado


# --- prioridade dos locais ---------------------------------------------------------------


def test_prioridade_dos_locais_segue_a_ordem_da_planilha(relogio, pasta_dados):
    relogio(2026, 12, 16)
    arquivo = pasta_dados / "agenda_plantao.csv"
    texto = arquivo.read_text(encoding="utf-8")
    trocado = texto.replace("Guarapiranga, Guido Caloi, Campo Limpo e Interlagos", "Interlagos, Campo Limpo e Guarapiranga")
    assert trocado != texto
    arquivo.write_text(trocado, encoding="utf-8")
    fonte_dados.limpar_cache()

    prioritarios = consultar_horarios_plantao("manha", visita=EscolhaDaVisita(horario="11h"))["locais_prioritarios"]
    recusou = EscolhaDaVisita(horario="11h", recusados=frozenset({"Interlagos", "Campo Limpo"}))
    outros = consultar_horarios_plantao("manha", visita=recusou)["outros_locais"]

    assert [l["local"] for l in prioritarios] == ["Interlagos", "Campo Limpo"]
    assert [l["local"] for l in outros] == ["Guarapiranga"]
    assert all(l["endereco"] for l in prioritarios + outros)


@pytest.mark.parametrize("local", [l["local"] for l in LOCAIS])
def test_qualquer_plantao_pedido_pelo_nome_vale_na_visita(local):
    assert _visita_escolhida(local=local)["local"] == local


def test_sem_horario_aceita_a_regiao_de_quem_recusou_todos_os_locais():
    assert passar_para_corretora("sem_horario", preferencia="plantão na Zona Leste") == {
        "passagem": "sem_horario",
        "preferencia": "plantão na Zona Leste",
    }
