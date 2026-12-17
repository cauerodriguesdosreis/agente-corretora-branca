"""Alerta para a corretora: configuração, texto e quando não sai."""

import pytest

from app.alerta import alertar_corretora, ler_configuracao, texto_do_alerta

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


async def test_envia_para_a_corretora_pelo_remetente(capsys):
    envio = EnvioFalso()
    ambiente = {"ALERTA_NUMERO": CORRETORA, "ALERTA_REMETENTE": CHIP, "WHATSAPP_NUMERO_EMPRESA": EMPRESA}

    await alertar_corretora(LEAD, "human_request", enviar=envio, ambiente=ambiente)

    ((para, texto, remetente),) = envio.enviados
    assert (para, remetente) == (CORRETORA, CHIP)
    assert "pediu para falar com você" in texto
    log = capsys.readouterr().out
    assert "Alerta enviado à corretora: human_request" in log
    assert LEAD not in log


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
