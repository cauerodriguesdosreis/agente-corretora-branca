"""Alerta para a corretora: configuração, texto e quando não sai."""

import pytest

from app import alerta
from app.guardrails import HandoffReason
from app.alerta import MAX_VARIAVEL, alertar_corretora, ler_configuracao, motivo_do_alerta, texto_do_alerta

_CONTATO_NO_BANCO = alerta._contato_no_banco

LEAD = "+5511999998888"
EMPRESA = "+5511900001111"
CORRETORA = "+5511988887777"
CHIP = "+5511977776666"
IRRITADO = "ficou irritado com o atendimento. Fale com ele assim que puder"

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def sem_contato_anterior(monkeypatch):
    # Nenhum teste daqui lê o banco de verdade; quem precisa troca de novo.
    async def nenhum(telefone):
        return (None, None)

    monkeypatch.setattr(alerta, "_contato_no_banco", nenhum)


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
    assert "Motivo: quer visitar segunda-feira, 15/12, às 11h, no plantão de Interlagos. Falta você" in texto


def test_texto_do_sem_horario_traz_a_preferencia():
    texto = texto_do_alerta(LEAD, "sem_horario", {"preferencia": "sábado de manhã"})

    assert "O cliente prefere: sábado de manhã. Falta você combinar com ele" in texto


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
        ["Maria Silva", LEAD, "quer visitar segunda-feira, 15/12, às 11h, no plantão de Interlagos. Falta você confirmar com o cliente"],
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
    assert "O cliente prefere: sábado à tarde. Falta" in variaveis[2]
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
    monkeypatch.setattr(alerta, "_contato_no_banco", _CONTATO_NO_BANCO)
    modelo = ModeloFalso()

    await alertar_corretora(LEAD, "irritado", enviar=EnvioFalso(), enviar_modelo=modelo, ambiente=AMBIENTE)

    assert modelo.enviados[0][2][0] == "(sem nome)"
    assert modelo.enviados[0][2][2] == IRRITADO
    log = capsys.readouterr().out
    assert "nome do lead não lido" in log
    assert "contato anterior não lido (RuntimeError)" in log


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


VISITA = {"dia": "segunda-feira, 28/12", "horario": "19h", "local": "Guarapiranga"}


@pytest.mark.parametrize("motivo", [m.value for m in HandoffReason])
def test_todo_motivo_tem_texto_completo_e_sem_ponto_no_fim(motivo):
    texto = motivo_do_alerta(motivo, {**VISITA, "preferencia": "sábado à tarde"})
    assert motivo in alerta.MOTIVOS
    assert not texto.endswith(".")
    assert "{" not in texto and "não informado" not in texto
    assert len(texto) <= MAX_VARIAVEL


def test_rascunho_bloqueado_serve_para_resposta_travada_e_quebrada():
    assert motivo_do_alerta("rascunho_bloqueado") == (
        "mandou uma mensagem que o Cauê não conseguiu responder. Falta você responder"
    )


def test_alerta_sem_o_detalhe_ainda_sai():
    assert "quer visitar (não informado)" in motivo_do_alerta("visita_escolhida")


async def test_contato_anterior_vai_em_toda_passagem_no_modelo_e_no_texto():
    modelo, envio = ModeloFalso(), EnvioFalso()

    async def ja_teve(telefone):
        return (True, "reprovou por renda com outro corretor")

    await alertar_corretora(
        LEAD, "insistiu_em_valor", enviar=envio, enviar_modelo=modelo, buscar_nome=nome_maria,
        buscar_contato=ja_teve, ambiente=AMBIENTE,
    )
    await alertar_corretora(
        LEAD, "irritado", enviar=envio, enviar_modelo=ModeloFalso(falhar=True), buscar_nome=nome_maria,
        buscar_contato=ja_teve, ambiente=AMBIENTE,
    )

    assert modelo.enviados[0][2][2] == (
        "insistiu em saber valores e não recebeu nenhum número. Falta você explicar. "
        "Já teve contato antes: reprovou por renda com outro corretor"
    )
    ((_, texto, _),) = envio.enviados
    assert texto.splitlines()[-1] == "Já teve contato antes: reprovou por renda com outro corretor"


def test_contato_anterior_sem_motivo_e_sem_contato():
    assert motivo_do_alerta("irritado", contato=(True, None)) == f"{IRRITADO}. Já teve contato antes"
    assert motivo_do_alerta("irritado", contato=(False, None)) == IRRITADO
    assert "contato" not in texto_do_alerta(LEAD, "irritado", contato=(None, "x"))


async def test_visita_e_contato_anterior_cabem_na_variavel():
    modelo = ModeloFalso()
    motivo = "não consegui juntar a renda com a minha irmã na época e o corretor sumiu"

    async def ja_teve(telefone):
        return (True, motivo)

    await alertar_corretora(
        LEAD, "visita_escolhida", {"dia": "segunda-feira, 15/12", "horario": "11h", "local": "Campo Limpo"},
        enviar=EnvioFalso(), enviar_modelo=modelo, buscar_nome=nome_maria, buscar_contato=ja_teve, ambiente=AMBIENTE,
    )

    variavel = modelo.enviados[0][2][2]
    assert variavel.endswith(f"Já teve contato antes: {motivo}")
    assert len(variavel) <= MAX_VARIAVEL



def test_contato_anterior_sem_motivo_repetido_nem_ponto_final():
    # O modelo já começa com "Motivo:" e termina com ponto.
    variavel = motivo_do_alerta("irritado", contato=(True, "reprovou por renda."))
    assert variavel == f"{IRRITADO}. Já teve contato antes: reprovou por renda"
    assert variavel.count("Motivo") == 0 and not variavel.endswith(".")
    assert motivo_do_alerta("irritado", contato=(True, "  ")).endswith("Já teve contato antes")


# --- ALERTA_NUMERO na subida ------------------------------------------------------


@pytest.mark.parametrize("ambiente", [{}, {"ALERTA_NUMERO": ""}, {"ALERTA_NUMERO": "   "}])
def test_producao_sem_alerta_numero_derruba_a_subida(ambiente):
    with pytest.raises(RuntimeError, match="ALERTA_NUMERO é obrigatório com AGENTE_MODO=producao"):
        alerta.conferir_na_subida({"AGENTE_MODO": "producao", **ambiente})


def test_producao_com_alerta_numero_sobe_sem_aviso(capsys):
    config = alerta.conferir_na_subida({"AGENTE_MODO": "producao", "ALERTA_NUMERO": "+5511900000001"})

    assert config.numero == "+5511900000001"
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize("modo", ["teste", "observacao", ""])
def test_teste_e_observacao_sem_alerta_numero_sobem_com_aviso(modo, capsys):
    config = alerta.conferir_na_subida({"AGENTE_MODO": modo})

    assert config.numero is None
    assert "Aviso: ALERTA_NUMERO vazio, nenhum alerta de passagem vai sair" in capsys.readouterr().out


def test_alerta_numero_fora_do_e164_derruba_tambem_em_producao():
    with pytest.raises(RuntimeError, match="E.164"):
        alerta.conferir_na_subida({"AGENTE_MODO": "producao", "ALERTA_NUMERO": "11900000001"})
