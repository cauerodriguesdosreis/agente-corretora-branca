"""Alerta para a corretora: configuração, texto e quando não sai."""

import pytest

from app.alerta import alertar_corretora, ler_configuracao, motivo_do_alerta, texto_do_alerta

LEAD = "+5511999998888"
EMPRESA = "+5511900001111"
CORRETORA = "+5511988887777"
CHIP = "+5511977776666"

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


class EnvioFalso:
    def __init__(self):
        self.enviados = []

    async def __call__(self, para, texto, remetente=None):
        self.enviados.append((para, texto, remetente))
        return "wamid.alerta"


def test_texto_traz_numero_motivo_e_visita():
    detalhe = {"dia": "segunda-feira, 15/12", "horario": "11h", "local": "Interlagos"}

    texto = texto_do_alerta(LEAD, "visita_escolhida", detalhe)

    assert LEAD in texto
    assert "https://wa.me/5511999998888" in texto
    assert "escolheu a visita" in texto
    assert "segunda-feira, 15/12, às 11h, no plantão de Interlagos" in texto
    assert "Visita" not in texto_do_alerta(LEAD, "irritado")


def test_texto_do_sem_horario_traz_a_preferencia():
    texto = texto_do_alerta(LEAD, "sem_horario", {"preferencia": "sábado de manhã"})

    assert "combine o horário com o cliente" in texto
    assert "Prefere: sábado de manhã" in texto
    assert "Visita" not in texto


def test_remetente_padrao_e_o_numero_da_empresa():
    config = ler_configuracao({"ALERTA_NUMERO": CORRETORA, "WHATSAPP_NUMERO_EMPRESA": EMPRESA})
    assert (config.numero, config.remetente) == (CORRETORA, EMPRESA)
    config = ler_configuracao({"ALERTA_NUMERO": CORRETORA, "ALERTA_REMETENTE": CHIP, "WHATSAPP_NUMERO_EMPRESA": EMPRESA})
    assert config.remetente == CHIP
    assert ler_configuracao({}).numero is None


@pytest.mark.parametrize("variavel", ["ALERTA_NUMERO", "ALERTA_REMETENTE"])
def test_numero_fora_do_e164_derruba_a_subida(variavel):
    with pytest.raises(RuntimeError, match=variavel):
        ler_configuracao({variavel: "11988887777"})


class ModeloFalso:
    def __init__(self, falhar=False):
        self.enviados = []
        self.falhar = falhar

    async def __call__(self, para, nome, variaveis, remetente=None):
        if self.falhar:
            raise RuntimeError("modelo ainda não aprovado")
        self.enviados.append((para, nome, variaveis, remetente))
        return "wamid.modelo"


async def nome_maria(telefone):
    return "Maria  Silva"


AMBIENTE = {"ALERTA_NUMERO": CORRETORA, "ALERTA_REMETENTE": CHIP, "WHATSAPP_NUMERO_EMPRESA": EMPRESA}


async def test_alerta_sai_pelo_modelo(capsys):
    modelo, envio = ModeloFalso(), EnvioFalso()

    await alertar_corretora(
        LEAD, "visita_escolhida", {"dia": "segunda-feira, 15/12", "horario": "11h", "local": "Interlagos"},
        enviar=envio, enviar_modelo=modelo, buscar_nome=nome_maria, ambiente=AMBIENTE,
    )

    assert modelo.enviados == [(
        CORRETORA,
        "alerta_passagem",
        ["Maria Silva", LEAD, "escolheu a visita, falta confirmar: segunda-feira, 15/12, às 11h, no plantão de Interlagos"],
        CHIP,
    )]
    assert envio.enviados == []
    log = capsys.readouterr().out
    assert "Alerta enviado à corretora: visita_escolhida" in log
    assert LEAD not in log and "Maria" not in log


async def test_sem_nome_e_preferencia_viram_variaveis_validas():
    modelo = ModeloFalso()

    async def sem_nome(telefone):
        return None

    await alertar_corretora(
        LEAD, "sem_horario", {"preferencia": "sábado\nà tarde"},
        enviar=EnvioFalso(), enviar_modelo=modelo, buscar_nome=sem_nome, ambiente=AMBIENTE,
    )

    (_, _, variaveis, _), = modelo.enviados
    assert variaveis[0] == "(sem nome)"
    assert variaveis[2].endswith("Prefere: sábado à tarde")
    assert all("\n" not in v for v in variaveis)


async def test_modelo_recusado_vai_como_texto(capsys):
    envio = EnvioFalso()

    await alertar_corretora(
        LEAD, "human_request", enviar=envio, enviar_modelo=ModeloFalso(falhar=True), buscar_nome=nome_maria, ambiente=AMBIENTE,
    )

    ((para, texto, remetente),) = envio.enviados
    assert (para, remetente) == (CORRETORA, CHIP)
    assert "pediu para falar com você" in texto
    log = capsys.readouterr().out
    assert "modelo recusado (RuntimeError), vai como texto" in log
    assert "modelo ainda não aprovado" not in log and LEAD not in log


async def test_nome_que_nao_le_do_banco_nao_impede_o_alerta(monkeypatch, capsys):
    from app import repositorio

    def banco_fora(*args):
        raise RuntimeError("sem banco")

    monkeypatch.setattr(repositorio, "executar", banco_fora)
    modelo = ModeloFalso()

    await alertar_corretora(LEAD, "irritado", enviar=EnvioFalso(), enviar_modelo=modelo, ambiente=AMBIENTE)

    assert modelo.enviados[0][2][0] == "(sem nome)"
    assert "nome do lead não lido" in capsys.readouterr().out


async def test_sem_alerta_numero_nao_envia(capsys):
    envio = EnvioFalso()

    await alertar_corretora(LEAD, "irritado", enviar=envio, ambiente={"WHATSAPP_NUMERO_EMPRESA": EMPRESA})

    assert envio.enviados == []
    assert "ALERTA_NUMERO vazio" in capsys.readouterr().out


async def test_remetente_igual_ao_destinatario_nao_envia(capsys):
    envio = EnvioFalso()

    await alertar_corretora(
        LEAD, "irritado", enviar=envio, ambiente={"ALERTA_NUMERO": EMPRESA, "WHATSAPP_NUMERO_EMPRESA": EMPRESA}
    )

    assert envio.enviados == []
    log = capsys.readouterr().out
    assert "remetente igual ao destinatário, nada enviado" in log
    assert EMPRESA not in log and LEAD not in log


def test_alerta_de_mei_diz_mei():
    assert motivo_do_alerta("mei") == "MEI"
