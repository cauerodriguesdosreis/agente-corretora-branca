"""Retomada de resposta interrompida (ADR 0009), com banco, IA, envio e relógio falsos.

A morte do processo é um CancelledError no envio: como no encerramento de
verdade, nada depois dele roda, nem o registro do turno. O SQL e a corrida
entre dois processos estão em tests/test_repositorio.py.
"""

import asyncio
from datetime import timedelta

import pytest

from app import atendimento, janela, repositorio, retomada, roteiro
from app.agent import APRESENTACAO
from app.guardrails import HandoffReason
from app.llm import LimiteDoProvedor
from app.prompts import BOAS_VINDAS, ponte
from tests.test_atendimento import (
    DE_DIA,
    DE_NOITE,
    LEAD,
    NUMERO_MASCARADO,
    AlertaFalso,
    BancoFalso,
    EnvioFalso,
    IAFalsa,
    IAQueMede,
)

pytestmark = pytest.mark.anyio

ABERTURA = roteiro.abertura(None, DE_DIA)
PONTE = [APRESENTACAO, *ponte(HandoffReason.SPECIAL_CASE)]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def banco(monkeypatch):
    falso = BancoFalso()
    monkeypatch.setattr(repositorio, "executar", falso.executar)
    monkeypatch.setattr(atendimento, "OLHAR_ABERTURA_SEGUNDOS", 1)
    monkeypatch.setattr(atendimento, "em_andamento", set())
    monkeypatch.setenv("AGENTE_MODO", "teste")
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)
    monkeypatch.delenv("ALERTA_NUMERO", raising=False)
    return falso


class Mundo:
    """Um processo por vez: atende, morre depois de n balões, e o seguinte varre."""

    def __init__(self, banco):
        self.banco = banco
        self.envio = EnvioFalso()
        self.alerta = AlertaFalso()
        self.ia = IAFalsa()

    @property
    def textos(self):
        return [t for _, t in self.envio.enviados]

    async def atender(self, mensagem, morre_depois_de=None, alertar=None):
        async def enviar(para, texto):
            if morre_depois_de is not None and len(self.envio.enviados) >= morre_depois_de:
                raise asyncio.CancelledError
            return await self.envio(para, texto)

        tarefa = atendimento.processar(
            mensagem, espera=0, llm=self.ia, enviar=enviar, alertar=alertar or self.alerta, agora=lambda: self.banco.relogio
        )
        if morre_depois_de is None and alertar is None:
            await tarefa
        else:
            with pytest.raises(asyncio.CancelledError):
                await tarefa

    async def varrer(self, depois_de=61, enviar=None):
        self.banco.relogio += timedelta(seconds=depois_de)
        await retomada.varrer(
            llm=self.ia, enviar=enviar or self.envio, alertar=self.alerta, agora=lambda: self.banco.relogio
        )

    def situacoes(self):
        return [(g.resposta.tipo, g.situacao) for g in self.banco.respostas]


@pytest.fixture
def mundo(banco):
    return Mundo(banco)


# --- registro -------------------------------------------------------------------


async def test_resposta_e_gravada_inteira_antes_do_primeiro_balao(mundo, banco):
    mensagem = banco.gravar_do_lead("Oi")

    await mundo.atender(mensagem, morre_depois_de=0)

    (gravada,) = banco.respostas
    assert (gravada.origem, gravada.situacao) == (mensagem.wamid, "aberta")
    assert (list(gravada.resposta.baloes), gravada.resposta.enviados) == (ABERTURA, 0)
    assert banco.turnos == []  # processo morto não registra turno


async def test_cada_tipo_de_resposta_e_gravado_e_fechado(mundo, banco):
    banco.relogio = DE_NOITE
    await mundo.atender(banco.gravar_do_lead("Oi"))
    banco.relogio = DE_DIA + timedelta(days=1)
    for texto in ("Bom dia", "Quero saber mais", "Sou aposentado"):
        await mundo.atender(banco.gravar_do_lead(texto))

    assert mundo.situacoes() == [(t, "concluida") for t in ("boas_vindas", "abertura", "resposta", "passagem")]
    assert all(g.resposta.enviados == len(g.resposta.baloes) for g in banco.respostas)


# --- morte no meio ----------------------------------------------------------------


async def test_morte_depois_do_segundo_balao_da_abertura(mundo, banco, capsys):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    assert mundo.textos == ABERTURA[:2]

    await mundo.varrer(depois_de=59)
    assert mundo.textos == ABERTURA[:2]  # ainda pode estar viva

    await mundo.varrer(depois_de=2)
    await mundo.varrer()

    assert mundo.textos == ABERTURA
    assert mundo.situacoes() == [("abertura", "concluida")]
    log = capsys.readouterr().out
    assert f"Retomada: abertura interrompida, faltam 2 balão(ões) {NUMERO_MASCARADO}" in log
    assert LEAD not in log and ABERTURA[2] not in log


async def test_morte_antes_do_primeiro_balao_com_a_resposta_gravada(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=0)

    await mundo.varrer()

    assert mundo.textos == ABERTURA


async def test_morte_antes_de_gravar_a_resposta_atende_de_novo_uma_vez(mundo, banco):
    banco.gravar_do_lead("Oi")  # o processo morreu na espera de 6 s ou com a IA pensando

    await mundo.varrer(depois_de=119)
    assert mundo.textos == []

    await mundo.varrer(depois_de=2)
    await mundo.varrer()

    assert mundo.textos == ABERTURA
    assert [t["resultado"] for t in banco.turnos] == ["respondeu"]


async def test_reprocessa_uma_vez_so_mesmo_sem_conseguir(mundo, banco, monkeypatch):
    banco.gravar_do_lead("Oi")
    chamadas = []

    async def morre_de_novo(mensagem, **_):
        chamadas.append(mensagem.wamid)

    monkeypatch.setattr(atendimento, "processar", morre_de_novo)
    await mundo.varrer(depois_de=121)
    await mundo.varrer()

    assert len(chamadas) == 1


async def test_falha_do_provedor_tem_registro_e_nao_reprocessa(mundo, banco):
    banco.ja_abriu()
    mundo.ia = IAQueMede(erro=LimiteDoProvedor("limite_de_requisicoes", 429, 2))
    await mundo.atender(banco.gravar_do_lead("Tem em Interlagos?"))
    assert [t["resultado"] for t in banco.turnos] == ["limite_do_provedor"]

    await mundo.varrer(depois_de=300)

    assert mundo.ia.chamadas == 1


async def test_quem_ainda_esta_sendo_atendido_por_este_processo_nao_e_reprocessado(mundo, banco):
    mensagem = banco.gravar_do_lead("Oi")
    atendimento.em_andamento.add(mensagem.wamid)  # a IA está levando minutos

    await mundo.varrer(depois_de=300)

    assert mundo.textos == [] and banco.reprocessadas == set()


# --- passagem -----------------------------------------------------------------------


async def test_morte_no_meio_da_ponte_termina_a_ponte_e_alerta_uma_vez(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Sou aposentado"), morre_depois_de=1)
    assert banco.estados[LEAD] == "corretora" and mundo.alerta.alertas == []

    await mundo.varrer()
    await mundo.varrer()

    assert mundo.textos == PONTE
    assert mundo.alerta.alertas == [(LEAD, "special_case", None)]
    assert mundo.situacoes() == [("passagem", "concluida")]


async def test_morte_entre_a_ponte_e_o_alerta_manda_so_o_alerta(mundo, banco):
    async def morre(*_):
        raise asyncio.CancelledError

    await mundo.atender(banco.gravar_do_lead("Meu nome está sujo"), alertar=morre)
    ja_enviados = list(mundo.textos)
    banco.fichas.clear()

    await mundo.varrer()
    await mundo.varrer()

    assert mundo.textos == ja_enviados
    assert mundo.alerta.alertas == [(LEAD, "name_restriction", None)]
    # O status também pode não ter sido gravado: vai de novo.
    assert banco.fichas == [(LEAD, None, "nutricao", "restricao_nome")]


async def test_alerta_ja_enviado_nao_se_repete(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Sou aposentado"), morre_depois_de=1)
    banco.marcar_alerta(1)

    await mundo.varrer()

    assert mundo.textos == PONTE
    assert mundo.alerta.alertas == []


async def test_corretora_que_ja_escreveu_dispensa_a_ponte_mas_nao_o_alerta(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Sou aposentado"), morre_depois_de=1)
    eco = banco.gravar_do_lead("Oi, aqui é a corretora")
    banco.linhas[-1].autor = "corretora"
    assert eco.wamid

    await mundo.varrer()

    assert mundo.textos == PONTE[:1]
    assert len(mundo.alerta.alertas) == 1
    assert mundo.situacoes() == [("passagem", "cancelada")]


async def test_lead_que_escreve_no_meio_da_ponte_ainda_recebe_o_resto(mundo, banco):
    # O agente não vai responder à mensagem nova: a ponte é o retorno que ele tem.
    await mundo.atender(banco.gravar_do_lead("Sou aposentado"), morre_depois_de=1)
    banco.gravar_do_lead("oi?")

    await mundo.varrer()

    assert mundo.textos == PONTE


@pytest.mark.parametrize("trava", ["desligado", "noite"])
def test_trava_segura_a_ponte_mas_nao_o_alerta(mundo, banco, trava):
    async def cenario():
        await mundo.atender(banco.gravar_do_lead("Sou aposentado"), morre_depois_de=1)
        if trava == "desligado":
            banco.ligado = False
        else:
            banco.relogio = DE_NOITE
        await mundo.varrer()
        await mundo.varrer()
        assert mundo.textos == PONTE[:1]
        assert len(mundo.alerta.alertas) == 1

        banco.ligado = True
        if trava == "noite":
            banco.relogio = DE_DIA + timedelta(hours=20)
        await mundo.varrer()
        assert mundo.textos == PONTE
        assert len(mundo.alerta.alertas) == 1

    asyncio.run(cenario())


# --- travas ---------------------------------------------------------------------------


async def test_desligado_espera_o_ligar(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    banco.ligado = False

    await mundo.varrer()
    assert mundo.textos == ABERTURA[:2]

    banco.ligado = True
    await mundo.varrer()
    assert mundo.textos == ABERTURA


async def test_corretora_que_assumiu_cancela(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    banco.estados[LEAD] = "corretora"

    await mundo.varrer()

    assert mundo.textos == ABERTURA[:2]
    assert mundo.situacoes() == [("abertura", "cancelada")]


async def test_mensagem_mais_nova_cancela_o_resto_da_resposta(mundo, banco):
    banco.ja_abriu()
    await mundo.atender(banco.gravar_do_lead("Primeiro contato"), morre_depois_de=1)
    banco.gravar_do_lead("tem em Interlagos?")

    await mundo.varrer()

    assert mundo.textos == ["Maravilha! 😊"]
    assert mundo.situacoes() == [("resposta", "cancelada")]


async def test_fora_do_horario_espera_as_6h(mundo, banco):
    banco.relogio = DE_NOITE.replace(hour=20, minute=59)
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)

    await mundo.varrer()
    assert len(mundo.textos) == 2

    banco.relogio = DE_NOITE.replace(hour=6, minute=0) + timedelta(days=1)
    await mundo.varrer()
    assert len(mundo.textos) == 4


async def test_numero_fora_do_modo_nao_recebe(mundo, banco, monkeypatch):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    banco.gravar_do_lead("Oi", telefone="+5521988887777")
    monkeypatch.setenv("NUMEROS_LIBERADOS", "+5511900000000")

    await mundo.varrer(depois_de=200)

    assert mundo.textos == ABERTURA[:2]
    assert banco.reprocessadas == set()


async def test_passou_de_23h_cancela(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)

    await mundo.varrer(depois_de=23 * 3600)

    assert mundo.textos == ABERTURA[:2]
    assert mundo.situacoes() == [("abertura", "cancelada")]


async def test_reservada_por_outro_processo_nao_manda(mundo, banco, monkeypatch):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    monkeypatch.setattr(banco, "reservar_resposta", lambda *_: False)

    await mundo.varrer()

    assert mundo.textos == ABERTURA[:2]


async def test_processo_lento_que_perdeu_a_reserva_para_de_mandar(mundo, banco):
    async def outro_assume(para, texto):
        banco._mudar(1, retomadas=1)
        return await mundo.envio(para, texto)

    await atendimento.processar(
        banco.gravar_do_lead("Oi"), espera=0, llm=mundo.ia, enviar=outro_assume, agora=lambda: DE_DIA
    )

    assert mundo.textos == ABERTURA[:1]
    assert mundo.situacoes() == [("abertura", "aberta")]  # quem fecha é o novo dono


async def test_envio_que_falha_e_tentado_de_novo_ate_o_limite(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)

    for _ in range(6):
        await mundo.varrer(enviar=EnvioFalso(falhar=True))

    assert banco.respostas[0].resposta.retomadas == atendimento.MAX_RETOMADAS
    assert mundo.situacoes() == [("abertura", "cancelada")]


async def test_ultimo_balao_enviado_e_nao_fechado_so_fecha(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"))
    banco._mudar(1, situacao="aberta")

    await mundo.varrer()

    assert mundo.textos == ABERTURA
    assert mundo.situacoes() == [("abertura", "concluida")]


# --- noite ----------------------------------------------------------------------------


async def test_boas_vindas_interrompida_sai_de_noite_e_nao_de_manha(mundo, banco):
    banco.relogio = DE_NOITE
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=0)
    await mundo.varrer()
    assert mundo.textos == [BOAS_VINDAS]

    banco._mudar(1, situacao="aberta", enviados=0)
    banco.relogio = DE_DIA + timedelta(days=1)
    await mundo.varrer()
    assert mundo.textos == [BOAS_VINDAS]


async def test_mensagem_da_noite_fica_para_a_retomada_da_manha(mundo, banco):
    banco.relogio = DE_NOITE
    banco.gravar_do_lead("Oi")
    banco.relogio = DE_DIA + timedelta(days=1)

    await mundo.varrer()

    assert mundo.textos == [] and banco.reprocessadas == set()


# --- lead que escreve depois de uma abertura cortada -------------------------------------


async def test_abertura_cortada_termina_antes_da_resposta_nova(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    banco.relogio += timedelta(seconds=61)

    await mundo.atender(banco.gravar_do_lead("Primeiro contato"))

    assert mundo.textos == [*ABERTURA, "Maravilha! 😊", "Você já fez análise de crédito?"]
    (chat,) = mundo.ia.chamadas
    # A IA vê a abertura inteira antes da mensagem nova.
    assert [m["content"] for m in chat[2:]] == [*ABERTURA, "Primeiro contato"]


async def test_abertura_andando_termina_antes_da_resposta_nova(mundo, banco, monkeypatch):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    esperas = []

    async def dormir(segundos):
        esperas.append(segundos)
        banco.relogio += timedelta(seconds=30)

    monkeypatch.setattr(atendimento.asyncio, "sleep", dormir)
    await mundo.atender(banco.gravar_do_lead("Primeiro contato"))

    assert mundo.textos[:4] == ABERTURA and len(mundo.textos) == 6
    assert esperas == [0, 1, 1]  # a espera inicial e duas olhadas, até passar dos 60 s


async def test_abertura_sem_nenhum_balao_da_lugar_a_uma_nova(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=0)
    banco.relogio += timedelta(seconds=61)

    await mundo.atender(banco.gravar_do_lead("alguém aí?"))

    assert mundo.textos == ABERTURA
    assert mundo.situacoes() == [("abertura", "cancelada"), ("abertura", "concluida")]


async def test_varredura_termina_a_abertura_e_a_mensagem_nova_continua_sem_resposta(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    banco.gravar_do_lead("Primeiro contato")  # o processo dela também morreu

    await mundo.varrer()
    assert mundo.textos == ABERTURA
    # O resto da abertura saiu depois, mas não responde à mensagem nova.
    assert banco.situacao(LEAD).respondida is False

    await mundo.varrer()
    assert mundo.textos[4:] == ["Maravilha! 😊", "Você já fez análise de crédito?"]


async def test_duas_mensagens_antes_do_resto_da_abertura_sao_as_novas(mundo, banco):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    banco.relogio += timedelta(seconds=61)
    banco.gravar_do_lead("Sou aposentado")

    await mundo.atender(banco.gravar_do_lead("tudo bem?"))

    # "Sou aposentado" ainda passa a conversa, embora a abertura tenha saído depois dela.
    assert banco.passagens == [(LEAD, "special_case", None)]
    assert mundo.textos == [*ABERTURA, *ponte(HandoffReason.SPECIAL_CASE)]


# --- janela das consultas (o Neon precisa suspender) ----------------------------------------


class Servidor:
    """vigiar() com relógio simulado: cada espera de 30 s passa na hora."""

    def __init__(self, mundo, monkeypatch):
        self.banco = mundo.banco
        self.segundos = 0.0
        self.consultas = []  # quando a retomada foi ao banco
        self.eventos = {}  # segundo -> o que acontece nele
        monkeypatch.setattr(janela, "_relogio", lambda: self.segundos)
        monkeypatch.setattr(janela, "_aberta_ate", float("-inf"))
        varrer, executar = retomada.varrer, repositorio.executar

        async def com_falsos():
            await varrer(llm=mundo.ia, enviar=mundo.envio, alertar=mundo.alerta, agora=lambda: self.banco.relogio)

        def contar(funcao, *args):
            self.consultas.append(self.segundos)
            return executar(funcao, *args)

        monkeypatch.setattr(retomada, "varrer", com_falsos)
        monkeypatch.setattr(repositorio, "executar", contar)
        self.monkeypatch = monkeypatch

    async def rodar(self, minutos):
        fim = self.segundos + minutos * 60

        async def dormir(segundos):
            if self.segundos >= fim:
                raise asyncio.CancelledError
            self.segundos += segundos
            self.banco.relogio += timedelta(seconds=segundos)
            for quando in [q for q in self.eventos if q <= self.segundos]:
                self.eventos.pop(quando)()

        with self.monkeypatch.context() as troca:
            troca.setattr(retomada.asyncio, "sleep", dormir)
            with pytest.raises(asyncio.CancelledError):
                await retomada.vigiar()

    def consultas_depois_de(self, minutos):
        return [c for c in self.consultas if c >= minutos * 60]


@pytest.fixture
def servidor(mundo, monkeypatch):
    return Servidor(mundo, monkeypatch)


def evento():
    janela.abrir(janela.ATIVIDADE_SEGUNDOS)


async def test_parado_so_consulta_nos_10_minutos_da_subida(servidor):
    await servidor.rodar(minutos=24 * 60)

    assert servidor.consultas and servidor.consultas_depois_de(10) == []


async def test_evento_reabre_a_janela_por_5_minutos(servidor):
    servidor.eventos[60 * 60] = evento

    await servidor.rodar(minutos=180)

    depois = servidor.consultas_depois_de(10)
    assert depois[0] == 60 * 60 and depois[-1] == 65 * 60 - 30


@pytest.mark.parametrize("com_quem, abre", [("agente", True), ("corretora", False)])
async def test_mensagem_abre_a_janela_so_se_o_agente_atende(mundo, banco, monkeypatch, com_quem, abre):
    # Aberta antes da IA: é o que falta se o processo morrer enquanto ela pensa.
    monkeypatch.setattr(janela, "_aberta_ate", float("-inf"))
    mensagem = banco.gravar_do_lead("Oi")
    banco.estados[LEAD] = com_quem

    await mundo.atender(mensagem, morre_depois_de=0 if abre else None)

    assert janela.aberta() is abre


async def test_falha_do_banco_na_checagem_abre_a_janela(mundo, banco, monkeypatch):
    # Sem saber de quem é a conversa, a mensagem gravada não pode ficar esquecida.
    monkeypatch.setattr(janela, "_aberta_ate", float("-inf"))
    mensagem = banco.gravar_do_lead("Oi")

    async def fora_do_ar(*_, **__):
        raise ConnectionError

    monkeypatch.setattr(atendimento, "_banco", fora_do_ar)
    await mundo.atender(mensagem)

    assert janela.aberta()


async def test_subida_durante_um_deploy_retoma_a_abertura_cortada(servidor, mundo, banco):
    # O processo novo já está de pé quando o antigo morre, no 3º minuto dele.
    mensagem = banco.gravar_do_lead("Oi")
    aberta = banco.abrir_resposta(LEAD, mensagem.wamid, "abertura", ABERTURA, None, None)

    def antigo_manda_dois_e_morre():
        for i, balao in enumerate(ABERTURA[:2]):
            banco.registrar_envio(LEAD, f"antigo{i}", balao, aberta.id, i)

    banco.relogio -= timedelta(seconds=30)
    banco._mudar(aberta.id)
    servidor.eventos[30] = antigo_manda_dois_e_morre

    await servidor.rodar(minutos=60)

    assert mundo.textos == ABERTURA[2:]
    assert mundo.situacoes() == [("abertura", "concluida")]
    assert servidor.consultas_depois_de(10) == []


@pytest.mark.parametrize("trava", ["desligado", "noite", "modo"])
async def test_resposta_adiada_nao_segura_a_janela(servidor, mundo, banco, monkeypatch, trava):
    await mundo.atender(banco.gravar_do_lead("Oi"), morre_depois_de=2)
    servidor.consultas.clear()
    if trava == "desligado":
        banco.ligado = False
    elif trava == "noite":
        banco.relogio = DE_NOITE
    else:
        monkeypatch.setenv("NUMEROS_LIBERADOS", "+5511900000000")

    await servidor.rodar(minutos=60)
    assert mundo.textos == ABERTURA[:2]
    assert servidor.consultas and servidor.consultas_depois_de(10) == []

    # Liberada, sai no próximo evento.
    banco.ligado = True
    if trava == "noite":
        banco.relogio = DE_DIA + timedelta(hours=21)
    monkeypatch.setenv("NUMEROS_LIBERADOS", LEAD)
    servidor.eventos[servidor.segundos + 30] = evento
    await servidor.rodar(minutos=5)
    assert mundo.textos == ABERTURA


async def test_resposta_que_pode_sair_segura_a_janela_ate_terminar(servidor, mundo, banco):
    # Aberta por outro processo no fim da janela: ainda não faz 60 s que parou.
    def abre_e_morre():
        mensagem = banco.gravar_do_lead("Oi")
        banco.abrir_resposta(LEAD, mensagem.wamid, "abertura", ABERTURA, None, None)

    servidor.eventos[570] = abre_e_morre

    await servidor.rodar(minutos=60)

    assert mundo.textos == ABERTURA
    assert servidor.consultas_depois_de(10)
    assert servidor.consultas_depois_de(14) == []


# --- tarefa da subida ---------------------------------------------------------------------


async def test_vigia_continua_depois_de_uma_falha(monkeypatch, capsys):
    voltas = []

    async def varrer():
        voltas.append(1)
        if len(voltas) == 1:
            raise RuntimeError("texto que não pode ir ao log")

    monkeypatch.setattr(retomada, "varrer", varrer)
    monkeypatch.setattr(janela, "_aberta_ate", float("-inf"))
    tarefa = asyncio.create_task(retomada.vigiar(intervalo=0))
    while len(voltas) < 3:
        await asyncio.sleep(0)
    tarefa.cancel()

    log = capsys.readouterr().out
    assert "Falha na retomada de respostas: RuntimeError" in log and "texto que" not in log
