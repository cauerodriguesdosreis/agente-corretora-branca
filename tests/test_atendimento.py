"""Fluxo do atendimento em background, com banco, IA, envio e relógio falsos."""

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from types import SimpleNamespace

import pytest

from app import atendimento, ferramentas, repositorio, roteiro
from app.agent import APRESENTACAO
from app.atendimento import (
    BOAS_VINDAS,
    DESCULPA,
    com_desculpa,
    inicio_fora_do_horario,
    processar,
    falta_retomada_da_manha,
    retomar,
    retomar_de_manha,
    separar_novas,
)
from app.controle import Pendente
from app.eventos import Mensagem
from app.guardrails import SAO_PAULO, HandoffReason
from app.prompts import ponte
from app.repositorio import Manha, Registro, Resposta, RespostaParada, SemProcessamento, Situacao

LEAD = "+5511999998888"
NUMERO_MASCARADO = "+55119****8888"
DE_DIA = datetime(2026, 12, 14, 10, 0, tzinfo=SAO_PAULO)
DE_NOITE = datetime(2026, 12, 14, 22, 30, tzinfo=SAO_PAULO)

# Testes async pelo plugin do anyio (já vem com o FastAPI), sem dependência nova.
pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@dataclass
class Linha:
    telefone: str
    wamid: str
    autor: str
    tipo: str
    texto: str | None
    em: datetime
    resposta_id: int | None = None


@dataclass
class RespostaGravada:
    """Linha da tabela respostas."""

    resposta: Resposta
    origem: str
    em: datetime
    situacao: str = "aberta"


class BancoFalso:
    """Faz o papel das funções do repositório chamadas por repositorio.executar.

    O SQL de verdade dessas funções é testado em tests/test_repositorio.py.
    """

    def __init__(self):
        self.linhas: list[Linha] = []
        self.estados: dict[str, str] = {}
        self.passagens: list[tuple] = []
        self.relogio = DE_DIA
        self.ligado = True  # controle_agente
        self.fichas: list[tuple] = []
        self.falhar_na_ficha = False
        self.turnos: list[dict] = []
        self.falhar_no_turno = False
        # retomada da manhã: o dia marcado no controle_agente e as pendentes
        self.manha: date | None = None
        self.pendentes: tuple = ()
        # Nome do perfil do WhatsApp por telefone (leads.nome).
        self.nomes: dict[str, str] = {}
        self.falhar_no_nome = False
        self.respostas: list[RespostaGravada] = []
        self.reprocessadas: set[str] = set()

    def executar(self, funcao, *args):
        return getattr(self, funcao.__name__)(*args)

    # Gravação que o webhook faz antes de agendar o atendimento.
    def gravar_do_lead(self, texto, telefone=LEAD, tipo="text") -> Mensagem:
        wamid = f"wamid.lead{len(self.linhas)}"
        self.linhas.append(Linha(telefone, wamid, "lead", tipo, texto, self.relogio))
        self.estados.setdefault(telefone, "agente")
        return Mensagem(wamid, telefone, "lead", tipo, texto, None, None, None)

    def ja_abriu(self, telefone=LEAD):
        """Lead que já escreveu e recebeu a abertura: o próximo turno vai para a IA."""
        self.gravar_do_lead("Oi", telefone=telefone)
        for i, balao in enumerate(roteiro.abertura(None, DE_DIA)):
            self.registrar_envio(telefone, f"abertura{i}.{telefone}", balao)

    def nome_do_lead(self, telefone):
        if self.falhar_no_nome:
            raise RuntimeError("banco fora do ar")
        return self.nomes.get(telefone)

    def situacao(self, telefone):
        da_conversa = [l for l in self.linhas if l.telefone == telefone]
        do_lead = [i for i, l in enumerate(da_conversa) if l.autor == "lead"]
        respondida = self._respondida_ate(da_conversa) >= (do_lead[-1] if do_lead else 0)
        ultima = da_conversa[do_lead[-1]].wamid if do_lead else None
        return Situacao(self.estados.get(telefone), ultima, self.ligado, respondida)

    def _respondida_ate(self, da_conversa):
        """Posição da última mensagem respondida; balão de uma resposta conta na da origem dela."""
        onde = {l.wamid: i for i, l in enumerate(da_conversa)}
        return max(
            (
                onde[self.origem_de(l)] if l.resposta_id else i
                for i, l in enumerate(da_conversa)
                if l.autor != "lead" and not (l.autor == "agente" and l.texto == BOAS_VINDAS)
            ),
            default=-1,
        )

    def origem_de(self, linha):
        return self.respostas[linha.resposta_id - 1].origem if linha.resposta_id else None

    def ultimas_mensagens(self, telefone, limite):
        da_conversa = [l for l in self.linhas if l.telefone == telefone][-limite:]
        return [Registro(l.autor, l.tipo, l.texto, l.wamid, self.origem_de(l)) for l in da_conversa]

    def passar_para_corretora(self, telefone, motivo, detalhe):
        if self.estados.get(telefone) == "corretora":
            return False
        self.estados[telefone] = "corretora"
        self.passagens.append((telefone, motivo, detalhe))
        return True

    def registrar_envio(self, telefone, wamid, texto, resposta_id=None, posicao=0):
        self.linhas.append(Linha(telefone, wamid, "agente", "text", texto, self.relogio, resposta_id))
        if resposta_id:
            self._mudar(resposta_id, enviados=posicao + 1)

    # Tabela respostas. O id é a posição na lista, a partir de 1.
    def _mudar(self, resposta_id, situacao=None, **campos):
        gravada = self.respostas[resposta_id - 1]
        gravada.resposta = replace(gravada.resposta, **campos)
        gravada.em = self.relogio
        gravada.situacao = situacao or gravada.situacao

    def _da_vez(self, resposta_id, retomadas):
        gravada = self.respostas[resposta_id - 1]
        return gravada.situacao == "aberta" and gravada.resposta.retomadas == retomadas

    def abrir_resposta(self, telefone, wamid, tipo, baloes, motivo, detalhe):
        noite = tipo == "boas_vindas"
        if any(g.origem == wamid and g.situacao != "cancelada" and (g.resposta.tipo == "boas_vindas") == noite for g in self.respostas):
            return None
        if tipo == "passagem" and not self.passar_para_corretora(telefone, motivo, detalhe):
            return None
        resposta = Resposta(len(self.respostas) + 1, telefone, tipo, tuple(baloes), motivo=motivo, detalhe=detalhe)
        self.respostas.append(RespostaGravada(resposta, wamid, self.relogio))
        return resposta

    def renovar_resposta(self, resposta_id, retomadas):
        if not self._da_vez(resposta_id, retomadas):
            return None
        self._mudar(resposta_id)
        return self.ligado

    def marcar_alerta(self, resposta_id):
        self._mudar(resposta_id, alerta_enviado=True)

    def fechar_resposta(self, resposta_id, retomadas, situacao):
        if self._da_vez(resposta_id, retomadas):
            self._mudar(resposta_id, situacao=situacao)

    def _parada_ha(self, gravada):
        return (self.relogio - gravada.em).total_seconds()

    def reservar_resposta(self, resposta_id, retomadas, segundos):
        if not self._da_vez(resposta_id, retomadas) or self._parada_ha(self.respostas[resposta_id - 1]) <= segundos:
            return False
        self._mudar(resposta_id, retomadas=retomadas + 1)
        return True

    def respostas_paradas(self, segundos):
        paradas = []
        for g in self.respostas:
            if g.situacao != "aberta" or self._parada_ha(g) <= segundos:
                continue
            da_conversa = [l for l in self.linhas if l.telefone == g.resposta.telefone]
            origem = next(i for i, l in enumerate(da_conversa) if l.wamid == g.origem)
            ultima = max(i for i, l in enumerate(da_conversa) if l.autor == "lead")
            corretora = any(l.autor == "corretora" for l in da_conversa[origem:])
            estado = self.estados[g.resposta.telefone]
            paradas.append(RespostaParada(g.resposta, estado, self.ligado, ultima > origem, da_conversa[ultima].em, corretora))
        return paradas

    def abertura_aberta(self, telefone, wamid):
        for g in reversed(self.respostas):
            if (g.resposta.telefone, g.resposta.tipo, g.situacao) == (telefone, "abertura", "aberta") and g.origem != wamid:
                return g.resposta, self._parada_ha(g)
        return None

    def mensagens_sem_processamento(self, minutos, horas):
        if not self.ligado:
            return []
        achadas = []
        for telefone in self.estados:
            ultima = [l for l in self.linhas if l.telefone == telefone and l.autor == "lead"][-1]
            idade = self.relogio - ultima.em
            rastro = {g.origem for g in self.respostas if g.situacao != "cancelada"} | {t["mensagem"] for t in self.turnos}
            if (
                self.estados[telefone] == "agente"
                and timedelta(minutes=minutos) < idade < timedelta(hours=horas)
                and ultima.wamid not in rastro | self.reprocessadas
                and not self.situacao(telefone).respondida
            ):
                achadas.append(SemProcessamento(ultima.wamid, telefone, ultima.em, ultima.em))
        return achadas

    def reservar_mensagem(self, wamid):
        nova = wamid not in self.reprocessadas
        self.reprocessadas.add(wamid)
        return nova

    def registrar_turno(self, telefone, consumo, resultado, custo, mensagem=None):
        if self.falhar_no_turno:
            raise RuntimeError("banco fora do ar")
        self.turnos.append(
            {
                "telefone": telefone,
                "modelo": consumo.modelo,
                "chamadas": consumo.chamadas,
                "tokens": (consumo.tokens_entrada, consumo.tokens_saida),
                "latencia_ms": consumo.latencia_ms,
                "ferramentas": list(consumo.ferramentas),
                "resultado": resultado,
                "custo": custo,
                "mensagem": mensagem,
            }
        )

    def atualizar_lead(self, telefone, campos, status, motivo_nutricao):
        if self.falhar_na_ficha:
            raise RuntimeError("banco fora do ar")
        self.fichas.append((telefone, campos, status, motivo_nutricao))
        return [*(campos or {}), *(["status", "motivo_nutricao"] if status else [])]

    def marcar_retomada_da_manha(self, hoje):
        if not self.ligado:
            return Manha.DESLIGADO, ()
        if self.manha is not None and self.manha >= hoje:
            return Manha.JA_FEITA, ()
        self.manha = hoje
        return Manha.MARCADA, self.pendentes

    def agente_enviou_desde(self, telefone, texto, desde):
        return any(
            l.telefone == telefone and l.autor == "agente" and l.texto == texto and l.em >= desde
            for l in self.linhas
        )

    def do_agente(self):
        return [(l.wamid, l.texto) for l in self.linhas if l.autor == "agente"]


class IAFalsa:
    def __init__(self, resposta="Maravilha! 😊\n\nVocê já fez análise de crédito?", ao_responder=None):
        self.resposta = resposta
        self.ao_responder = ao_responder
        self.chamadas = []

    def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
        self.chamadas.append(list(mensagens))
        if self.ao_responder:
            self.ao_responder()
        return SimpleNamespace(content=self.resposta, tool_calls=None)

    def completar(self, mensagens):
        return self.chamar(mensagens).content


class EnvioFalso:
    def __init__(self, falhar=False):
        self.enviados = []
        self.falhar = falhar

    async def __call__(self, para, texto):
        if self.falhar:
            raise RuntimeError(f"falhou ao enviar {texto}")
        self.enviados.append((para, texto))
        return f"wamid.agente{len(self.enviados)}"


@pytest.fixture(autouse=True)
def sem_alerta_real(monkeypatch):
    # Nenhum teste daqui manda alerta de verdade, mesmo com ALERTA_NUMERO no ambiente local.
    monkeypatch.delenv("ALERTA_NUMERO", raising=False)


class AlertaFalso:
    def __init__(self, falhar=False):
        self.alertas = []
        self.falhar = falhar

    async def __call__(self, telefone, motivo, detalhe):
        if self.falhar:
            raise RuntimeError(f"falhou o alerta de {telefone}")
        self.alertas.append((telefone, motivo, detalhe))


@pytest.fixture
def banco(monkeypatch):
    falso = BancoFalso()
    monkeypatch.setattr(repositorio, "executar", falso.executar)
    return falso


@pytest.fixture
def ia():
    return IAFalsa()


@pytest.fixture
def envio():
    return EnvioFalso()


@pytest.fixture
def atender(ia, envio):
    """Roda processar sem esperar os 6 s, com a IA, o envio e o relógio falsos."""

    async def rodar(mensagem, agora=DE_DIA):
        await processar(mensagem, espera=0, llm=ia, enviar=envio, agora=lambda: agora)

    return rodar


# --- caminho feliz -------------------------------------------------------------


async def test_primeiro_contato_recebe_a_abertura_sem_chamar_a_ia(banco, ia, envio, atender):
    banco.nomes[LEAD] = "ERICK Souza"

    await atender(banco.gravar_do_lead("Oi, vi o anúncio"))

    abertura = roteiro.abertura("Erick", DE_DIA)
    assert abertura[0] == "Olá Erick, bom dia!"
    assert ia.chamadas == []
    assert envio.enviados == [(LEAD, b) for b in abertura]
    assert banco.do_agente() == [(f"wamid.agente{i + 1}", b) for i, b in enumerate(abertura)]


async def test_falha_ao_ler_o_nome_nao_impede_a_abertura(banco, envio, atender, capsys):
    banco.falhar_no_nome = True

    await atender(banco.gravar_do_lead("Oi"))

    assert envio.enviados[0] == (LEAD, "Olá, bom dia!")
    assert f"Abertura: nome do lead não lido (RuntimeError), vai sem nome {NUMERO_MASCARADO}" in capsys.readouterr().out


async def test_nome_so_e_lido_na_abertura(banco, envio, atender):
    banco.ja_abriu()
    banco.falhar_no_nome = True

    await atender(banco.gravar_do_lead("Primeiro contato"))

    assert [t for _, t in envio.enviados] == ["Maravilha! 😊", "Você já fez análise de crédito?"]


async def test_cada_balao_vira_uma_mensagem_gravada_com_o_wamid(banco, ia, envio, atender):
    banco.ja_abriu()

    await atender(banco.gravar_do_lead("Primeiro contato"))

    assert envio.enviados == [(LEAD, "Maravilha! 😊"), (LEAD, "Você já fez análise de crédito?")]
    assert banco.do_agente()[-2:] == [
        ("wamid.agente1", "Maravilha! 😊"),
        ("wamid.agente2", "Você já fez análise de crédito?"),
    ]


async def test_o_que_ja_foi_respondido_vai_como_historico(banco, ia, envio, atender):
    await atender(banco.gravar_do_lead("Oi"))
    await atender(banco.gravar_do_lead("Primeiro contato"))

    (chat,) = ia.chamadas
    assert [m["role"] for m in chat] == ["system", "user", "assistant", "assistant", "assistant", "assistant", "user"]
    assert [m["content"] for m in chat[2:6]] == roteiro.abertura(None, DE_DIA)
    assert chat[-1] == {"role": "user", "content": "Primeiro contato"}
    # Na segunda resposta a abertura já saiu: só os balões da IA.
    assert [texto for _, texto in envio.enviados[4:]] == ["Maravilha! 😊", "Você já fez análise de crédito?"]


async def test_espera_o_tempo_configurado(banco, ia, envio, monkeypatch):
    esperas = []

    async def dormir(segundos):
        esperas.append(segundos)

    monkeypatch.setattr(atendimento.asyncio, "sleep", dormir)
    await processar(banco.gravar_do_lead("Oi"), llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert esperas == [6]


# --- debounce ------------------------------------------------------------------


async def test_mensagem_mais_nova_responde_e_a_anterior_desiste(banco, ia, envio, atender):
    banco.ja_abriu()
    primeira = banco.gravar_do_lead("Oi")
    segunda = banco.gravar_do_lead("Quanto custa o apartamento?")

    await atender(primeira)
    assert ia.chamadas == []
    assert envio.enviados == []

    await atender(segunda)
    (chat,) = ia.chamadas
    assert chat[-2:] == [
        {"role": "user", "content": "Oi"},
        {"role": "user", "content": "Quanto custa o apartamento?"},
    ]
    assert len(envio.enviados) == 2


async def test_mensagem_que_chega_durante_a_ia_cancela_o_envio(banco, envio, atender, monkeypatch):
    ia = IAFalsa(ao_responder=lambda: banco.gravar_do_lead("Moro em Interlagos"))
    banco.ja_abriu()

    await processar(banco.gravar_do_lead("Oi"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert len(ia.chamadas) == 1
    assert envio.enviados == []


# --- estado da conversa ----------------------------------------------------------


async def test_conversa_com_a_corretora_nao_responde(banco, ia, envio, atender):
    mensagem = banco.gravar_do_lead("Oi")
    banco.estados[LEAD] = "corretora"

    await atender(mensagem)

    assert ia.chamadas == []
    assert envio.enviados == []


# --- fora do horário ---------------------------------------------------------------


async def test_fora_do_horario_so_boas_vindas_uma_vez_por_noite(banco, ia, envio, atender):
    banco.relogio = DE_NOITE
    await atender(banco.gravar_do_lead("Boa noite, ainda tem apartamento?"), agora=DE_NOITE)
    assert envio.enviados == [(LEAD, BOAS_VINDAS)]
    assert banco.do_agente() == [("wamid.agente1", BOAS_VINDAS)]

    # Mesma noite, já de madrugada: não manda de novo.
    madrugada = DE_NOITE + timedelta(hours=6)
    banco.relogio = madrugada
    await atender(banco.gravar_do_lead("Oi?"), agora=madrugada)
    assert envio.enviados == [(LEAD, BOAS_VINDAS)]
    assert ia.chamadas == []

    # Na noite seguinte, manda outra vez.
    noite_seguinte = DE_NOITE + timedelta(days=1)
    banco.relogio = noite_seguinte
    await atender(banco.gravar_do_lead("Oi de novo"), agora=noite_seguinte)
    assert envio.enviados == [(LEAD, BOAS_VINDAS)] * 2
    assert ia.chamadas == []


async def test_fora_do_horario_com_a_corretora_nao_manda_boas_vindas(banco, envio, atender):
    mensagem = banco.gravar_do_lead("Oi")
    banco.estados[LEAD] = "corretora"

    await atender(mensagem, agora=DE_NOITE)

    assert envio.enviados == []


@pytest.mark.parametrize(
    "momento, inicio",
    [
        (datetime(2026, 12, 14, 22, 30), datetime(2026, 12, 14, 21, 0)),
        (datetime(2026, 12, 15, 5, 59), datetime(2026, 12, 14, 21, 0)),
        (datetime(2026, 12, 14, 21, 0), datetime(2026, 12, 14, 21, 0)),
    ],
)
def test_inicio_fora_do_horario(momento, inicio):
    assert inicio_fora_do_horario(momento.replace(tzinfo=SAO_PAULO)) == inicio.replace(tzinfo=SAO_PAULO)


# --- passagem para a corretora ---------------------------------------------------


async def test_handoff_nao_chama_a_ia_e_manda_a_ponte(banco, ia, envio, atender, capsys):
    await atender(banco.gravar_do_lead("Tenho nome sujo, consigo financiar?"))

    assert ia.chamadas == []
    assert [texto for _, texto in envio.enviados] == [APRESENTACAO, *ponte(HandoffReason.NAME_RESTRICTION)]
    assert banco.estados[LEAD] == "corretora"
    assert banco.passagens == [(LEAD, "name_restriction", None)]
    log = capsys.readouterr().out
    assert f"Passagem para a corretora: name_restriction {NUMERO_MASCARADO}" in log
    assert "sujo" not in log
    assert LEAD not in log


async def test_caso_especial_passa_para_a_corretora_com_a_ponte(banco, ia, envio, atender, capsys):
    await atender(banco.gravar_do_lead("Sou aposentado, consigo?"))

    (texto_da_ponte,) = ponte(HandoffReason.SPECIAL_CASE)
    assert ia.chamadas == []
    assert envio.enviados == [(LEAD, APRESENTACAO), (LEAD, texto_da_ponte)]
    assert [texto for _, texto in banco.do_agente()] == [APRESENTACAO, texto_da_ponte]
    assert banco.estados[LEAD] == "corretora"
    log = capsys.readouterr().out
    assert f"Passagem para a corretora: special_case {NUMERO_MASCARADO}" in log
    assert "aposentado" not in log
    assert LEAD not in log


async def test_imagem_do_lead_passa_para_a_corretora(banco, ia, envio, atender):
    await atender(banco.gravar_do_lead(None, tipo="image"))

    assert ia.chamadas == []
    assert banco.estados[LEAD] == "corretora"


async def test_rascunho_bloqueado_nao_e_enviado_e_vai_a_ponte(banco, envio, atender, capsys):
    ia = IAFalsa("Fica em R$ 230.000, e a parcela em 800 por mês 😊")
    banco.ja_abriu()

    await processar(banco.gravar_do_lead("Quanto custa?"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    baloes = ponte(HandoffReason.BLOCKED_DRAFT)
    assert [texto for _, texto in envio.enviados] == baloes
    assert [texto for _, texto in banco.do_agente()][-len(baloes):] == baloes
    assert banco.estados[LEAD] == "corretora"
    log = capsys.readouterr().out
    assert f"Passagem para a corretora: rascunho_bloqueado regra=currency_amount {NUMERO_MASCARADO}" in log
    assert "230" not in log


class IAQuePassaAVisita(IAFalsa):
    def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
        self.chamadas.append(list(mensagens))
        argumentos = '{"motivo": "visita_escolhida", "dia": "segunda-feira, 14/12", "horario": "11h", "local": "Interlagos"}'
        chamada = SimpleNamespace(id="1", type="function", function=SimpleNamespace(name="passar_para_corretora", arguments=argumentos))
        return SimpleNamespace(content=None, tool_calls=[chamada])


async def test_visita_escolhida_grava_o_detalhe_e_manda_a_ponte(banco, envio, capsys, monkeypatch):
    monkeypatch.setattr(ferramentas, "agora", lambda: datetime(2026, 12, 11, 10, tzinfo=SAO_PAULO))
    banco.gravar_do_lead("Quero visitar de manhã")
    banco.registrar_envio(LEAD, "wamid.horarios", "Tenho segunda-feira, 14/12, às 9h ou às 11h. Qual horário fica melhor?")
    banco.gravar_do_lead("às 11h")
    banco.registrar_envio(LEAD, "wamid.antes", "Fica melhor no plantão de Campo Limpo ou no de Interlagos?")
    ia = IAQuePassaAVisita()

    await processar(banco.gravar_do_lead("no de Interlagos"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    detalhe = {"dia": "segunda-feira, 14/12", "horario": "11h", "local": "Interlagos"}
    assert len(ia.chamadas) == 1
    assert banco.passagens == [(LEAD, "visita_escolhida", detalhe)]
    assert [texto for _, texto in envio.enviados] == ponte(HandoffReason.VISIT_CHOSEN, detalhe)
    assert "Interlagos" not in capsys.readouterr().out


async def test_ponte_sai_uma_vez_por_passagem(banco, ia, envio, atender):
    await atender(banco.gravar_do_lead("Sou aposentado"))
    # Depois da passagem a conversa é da corretora: outro gatilho não manda outra ponte.
    await atender(banco.gravar_do_lead("Quero falar com a corretora"))

    assert [texto for _, texto in envio.enviados] == [APRESENTACAO, *ponte(HandoffReason.SPECIAL_CASE)]
    assert banco.passagens == [(LEAD, "special_case", None)]


async def test_passagem_que_nao_muda_o_estado_nao_manda_ponte(banco, ia, envio, monkeypatch, capsys):
    # A corretora assumiu entre a checagem e a passagem: passar_para_corretora devolve False.
    mensagem = banco.gravar_do_lead("Quero falar com a corretora")
    monkeypatch.setattr(banco, "passar_para_corretora", lambda telefone, motivo, detalhe: False)

    await processar(mensagem, espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert envio.enviados == []
    assert f"ela já tinha assumido, nada enviado {NUMERO_MASCARADO}" in capsys.readouterr().out


async def test_toda_passagem_alerta_a_corretora_depois_da_ponte(banco, ia, envio):
    alerta = AlertaFalso()

    await processar(banco.gravar_do_lead("Quero falar com a corretora"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA, alertar=alerta)

    assert alerta.alertas == [(LEAD, "human_request", None)]
    assert envio.enviados[-1] == (LEAD, ponte(HandoffReason.HUMAN_REQUEST)[-1])


async def test_alerta_que_falha_nao_quebra_nada(banco, ia, envio, capsys):
    await processar(
        banco.gravar_do_lead("Sou pensionista"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA, alertar=AlertaFalso(falhar=True)
    )

    assert [texto for _, texto in envio.enviados] == [APRESENTACAO, *ponte(HandoffReason.SPECIAL_CASE)]
    assert banco.estados[LEAD] == "corretora"
    log = capsys.readouterr().out
    assert f"Falha no alerta: RuntimeError {NUMERO_MASCARADO}" in log
    assert LEAD not in log


async def test_ponte_que_falha_ainda_alerta(banco, ia, capsys):
    alerta = AlertaFalso()

    await processar(
        banco.gravar_do_lead("Sou pensionista"), espera=0, llm=ia, enviar=EnvioFalso(falhar=True), agora=lambda: DE_DIA, alertar=alerta
    )

    assert alerta.alertas == [(LEAD, "special_case", None)]
    assert banco.estados[LEAD] == "corretora"
    assert f"Falha na mensagem-ponte: RuntimeError {NUMERO_MASCARADO}" in capsys.readouterr().out


# --- falhas ----------------------------------------------------------------------


async def test_falha_no_envio_vai_para_o_log_sem_texto(banco, ia, atender, capsys):
    envio = EnvioFalso(falhar=True)

    await processar(banco.gravar_do_lead("Oi"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    log = capsys.readouterr().out
    assert f"Falha no atendimento: RuntimeError {NUMERO_MASCARADO}" in log
    assert "Oie" not in log
    assert banco.do_agente() == []


# --- separar_novas -----------------------------------------------------------------


def test_separar_novas_pega_as_do_lead_depois_da_ultima_resposta():
    registros = [
        Registro("lead", "text", "Oi", "w1"),
        Registro("agente", "text", "Oie!", "w2"),
        Registro("lead", "text", "Primeiro contato", "w3"),
        Registro("lead", "audio", None, "w4"),
    ]
    historico, novas = separar_novas(registros, "w4")
    assert historico == registros[:2]
    assert novas == registros[2:]


async def test_mensagem_gravada_durante_o_envio_ainda_e_respondida(banco, envio, atender):
    # O lead escreve enquanto os balões da resposta anterior são enviados:
    # a mensagem dele fica gravada antes dos balões.
    segunda = {}

    async def enviar_e_lead_escreve(para, texto):
        if not segunda:
            segunda["mensagem"] = banco.gravar_do_lead("Quanto custa?")
        return await envio(para, texto)

    ia = IAFalsa()
    banco.ja_abriu()
    await processar(banco.gravar_do_lead("Oi"), espera=0, llm=ia, enviar=enviar_e_lead_escreve, agora=lambda: DE_DIA)
    assert len(envio.enviados) == 2

    await atender(segunda["mensagem"])

    assert len(envio.enviados) == 4


async def test_resposta_incompleta_da_ia_nao_e_enviada(banco, envio, capsys):
    from app.llm import RespostaIncompleta

    class IACortada:
        def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
            raise RespostaIncompleta("length")

    banco.ja_abriu()
    await processar(banco.gravar_do_lead("Oi"), espera=0, llm=IACortada(), enviar=envio, agora=lambda: DE_DIA)

    assert envio.enviados == []
    assert f"Falha no atendimento: RespostaIncompleta {NUMERO_MASCARADO}" in capsys.readouterr().out


@pytest.mark.parametrize("motivo, status", [("limite_de_requisicoes", 429), ("pedido_grande_demais", 413)])
async def test_limite_do_provedor_vai_para_o_log_e_nao_responde(banco, envio, capsys, motivo, status):
    from app.llm import LimiteDoProvedor

    class IANoLimite:
        def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
            raise LimiteDoProvedor(motivo, status, len(mensagens))

    banco.ja_abriu()
    await processar(
        banco.gravar_do_lead("Quero saber do apartamento"),
        espera=0,
        llm=IANoLimite(),
        enviar=envio,
        agora=lambda: DE_DIA,
    )

    # Nada inventado para o lead e o agente continua com a conversa: a
    # próxima mensagem tenta de novo.
    assert envio.enviados == []
    assert banco.estados[LEAD] == "agente"
    log = capsys.readouterr().out
    # Prompt, "Oi" e os 4 balões da abertura no histórico, e a mensagem nova.
    assert f"motivo={motivo} status={status} mensagens_enviadas=7 historico=5 novas=1 {NUMERO_MASCARADO}" in log
    assert "apartamento" not in log
    assert LEAD not in log


# --- kill switch (ADR 0007) --------------------------------------------------------


async def test_desligado_nao_chama_a_ia_nem_envia(banco, ia, envio, atender, capsys):
    banco.ligado = False

    await atender(banco.gravar_do_lead("Oi, vi o anúncio"))

    assert ia.chamadas == []
    assert envio.enviados == []
    # A mensagem do lead continua gravada (ADR 0004) e a conversa com o agente.
    assert [l.texto for l in banco.linhas] == ["Oi, vi o anúncio"]
    assert banco.estados[LEAD] == "agente"
    log = capsys.readouterr().out
    assert f"Atendimento: agente desligado, nada enviado {NUMERO_MASCARADO}" in log
    assert LEAD not in log
    assert "anúncio" not in log


async def test_desligar_entre_a_ia_e_o_envio_impede_o_envio(banco, envio):
    ia = IAFalsa(ao_responder=lambda: setattr(banco, "ligado", False))
    banco.ja_abriu()

    await processar(banco.gravar_do_lead("Oi"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert len(ia.chamadas) == 1
    assert envio.enviados == []
    assert len(banco.do_agente()) == 4  # só a abertura de antes


async def test_desligar_entre_baloes_para_no_balao_seguinte(banco, ia, envio):
    async def enviar_e_desligar(para, texto):
        banco.ligado = False
        return await envio(para, texto)

    banco.ja_abriu()
    await processar(banco.gravar_do_lead("Oi"), espera=0, llm=ia, enviar=enviar_e_desligar, agora=lambda: DE_DIA)

    assert envio.enviados == [(LEAD, "Maravilha! 😊")]
    assert banco.do_agente()[-1] == ("wamid.agente1", "Maravilha! 😊")


async def test_desligado_fora_do_horario_nao_manda_boas_vindas(banco, envio, atender):
    banco.relogio = DE_NOITE
    banco.ligado = False

    await atender(banco.gravar_do_lead("Boa noite"), agora=DE_NOITE)

    assert envio.enviados == []


async def test_desligado_durante_a_ia_nem_passa_para_a_corretora(banco, envio):
    alerta = AlertaFalso()

    class IAQueDesligaEPassa(IAQuePassaAVisita):
        def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
            banco.ligado = False
            return super().chamar(mensagens, ferramentas, escolha_ferramenta)

    banco.gravar_do_lead("Oi")
    banco.registrar_envio(LEAD, "wamid.antes", "Campo Limpo ou Interlagos?")
    await processar(
        banco.gravar_do_lead("Interlagos"), espera=0, llm=IAQueDesligaEPassa(), enviar=envio, agora=lambda: DE_DIA, alertar=alerta
    )

    # Fica com o agente e a última mensagem é do lead: entra na conta do LIGAR.
    assert banco.estados[LEAD] == "agente"
    assert banco.passagens == []
    assert envio.enviados == []
    assert alerta.alertas == []


async def test_desligado_no_meio_da_ponte_ainda_alerta(banco, ia, envio):
    alerta = AlertaFalso()

    async def enviar_e_desligar(para, texto):
        banco.ligado = False
        return await envio(para, texto)

    await processar(
        banco.gravar_do_lead("Sou aposentado"), espera=0, llm=ia, enviar=enviar_e_desligar, agora=lambda: DE_DIA, alertar=alerta
    )

    # Só a apresentação saiu; a ponte não. A conversa já é da corretora, e o alerta avisa.
    assert envio.enviados == [(LEAD, APRESENTACAO)]
    assert banco.estados[LEAD] == "corretora"
    assert alerta.alertas == [(LEAD, "special_case", None)]


# --- retomada depois do LIGAR AGENTE (ADR 0007) ------------------------------------

OUTRO = "+5521988887777"


def _pendente_de(mensagem: Mensagem) -> Pendente:
    return Pendente(mensagem.telefone, None, DE_DIA, DE_DIA, mensagem.wamid, 1)


def test_desculpa_vem_antes_da_resposta_e_depois_da_apresentacao():
    assert com_desculpa(["Oi"]) == [DESCULPA, "Oi"]
    assert com_desculpa([APRESENTACAO, "Oi"]) == [APRESENTACAO, DESCULPA, "Oi"]
    # Na abertura, antes da pergunta que a fecha, depois de o agente dizer quem é.
    abertura = roteiro.abertura("Ana", DE_DIA)
    assert com_desculpa(abertura) == [*abertura[:-1], DESCULPA, abertura[-1]]


async def test_retomada_responde_cada_conversa_com_desculpa(banco):
    banco.linhas.append(Linha(LEAD, "wamid.agente.antes", "agente", "text", "Oi!", DE_DIA))
    banco.linhas.append(Linha(OUTRO, "wamid.agente.antes2", "agente", "text", "Oi!", DE_DIA))
    primeira = banco.gravar_do_lead("tem em Interlagos?")
    segunda = banco.gravar_do_lead("tem em Interlagos?", telefone=OUTRO)
    envio = EnvioFalso()

    await retomar(
        [_pendente_de(primeira), _pendente_de(segunda)],
        espaco=0, espera=0, llm=IAFalsa("Maravilha!"), enviar=envio, agora=lambda: DE_DIA,
    )

    assert envio.enviados == [(LEAD, DESCULPA), (LEAD, "Maravilha!"), (OUTRO, DESCULPA), (OUTRO, "Maravilha!")]


async def test_retomada_para_se_o_lead_escreveu_de_novo_ou_a_corretora_assumiu(banco):
    antiga = banco.gravar_do_lead("oi")
    banco.gravar_do_lead("alguém aí?")  # a mais nova responde pelo próprio processamento
    assumida = banco.gravar_do_lead("oi", telefone=OUTRO)
    banco.estados[OUTRO] = "corretora"
    envio = EnvioFalso()

    await retomar([_pendente_de(antiga), _pendente_de(assumida)], espaco=0, espera=0, llm=IAFalsa(), enviar=envio)

    assert envio.enviados == []


async def test_retomada_com_agente_desligado_de_novo_nao_envia(banco):
    mensagem = banco.gravar_do_lead("oi")
    banco.ligado = False
    envio = EnvioFalso()

    await retomar([_pendente_de(mensagem)], espaco=0, espera=0, llm=IAFalsa(), enviar=envio)

    assert envio.enviados == []


async def test_retomada_fora_do_horario_manda_so_a_boas_vindas(banco):
    mensagem = banco.gravar_do_lead("oi")
    envio = EnvioFalso()

    await retomar([_pendente_de(mensagem)], espaco=0, espera=0, llm=IAFalsa(), enviar=envio, agora=lambda: DE_NOITE)

    assert envio.enviados == [(LEAD, BOAS_VINDAS)]


async def test_retomada_que_vira_passagem_pede_desculpa_antes_da_ponte(banco):
    banco.linhas.append(Linha(LEAD, "wamid.agente.antes", "agente", "text", "Oi!", DE_DIA))
    mensagem = banco.gravar_do_lead("quero falar com a corretora")
    envio, alerta = EnvioFalso(), AlertaFalso()

    await retomar([_pendente_de(mensagem)], espaco=0, espera=0, llm=IAFalsa(), enviar=envio, alertar=alerta, agora=lambda: DE_DIA)

    assert [t for _, t in envio.enviados] == [DESCULPA, *ponte(HandoffReason.HUMAN_REQUEST)]
    assert [m for _, m, _ in alerta.alertas] == ["human_request"]


# --- ficha do lead (registrar_lead) --------------------------------------------------


def pede_registro(argumentos, conteudo="Perfeito!\n\nVocê trabalha registrado?"):
    chamada = SimpleNamespace(id="r", type="function", function=SimpleNamespace(name="registrar_lead", arguments=argumentos))
    return SimpleNamespace(content=conteudo, tool_calls=[chamada])


class IAQueRegistra(IAFalsa):
    def __init__(self, argumentos):
        super().__init__()
        self.argumentos = argumentos

    def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
        self.chamadas.append(list(mensagens))
        return pede_registro(self.argumentos)


async def test_ficha_do_lead_e_gravada_e_o_log_so_leva_os_nomes(banco, envio, capsys):
    banco.gravar_do_lead("Oi")
    banco.registrar_envio(LEAD, "wamid.antes", "Vai ser só no seu nome?")
    ia = IAQueRegistra('{"composicao_renda": "composta", "renda_bruta": 4321.5, "regiao_atual": "Grajaú"}')

    await processar(banco.gravar_do_lead("Junto com meu marido, ganho 4321,50"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert banco.fichas == [
        (LEAD, {"composicao_renda": "composta", "renda_bruta": 4321.5, "regiao_atual": "Grajaú"}, None, None)
    ]
    assert [t for _, t in envio.enviados] == ["Perfeito!", "Você trabalha registrado?"]
    log = capsys.readouterr().out
    assert f"Ficha do lead: campos=composicao_renda,renda_bruta,regiao_atual {NUMERO_MASCARADO}" in log
    assert "4321" not in log and "Grajaú" not in log and "composta" not in log
    assert LEAD not in log


async def test_falha_ao_gravar_a_ficha_nao_impede_a_resposta(banco, envio, capsys):
    banco.gravar_do_lead("Oi")
    banco.registrar_envio(LEAD, "wamid.antes", "Vai ser só no seu nome?")
    banco.falhar_na_ficha = True

    await processar(
        banco.gravar_do_lead("Só eu"), espera=0, llm=IAQueRegistra('{"composicao_renda": "individual"}'), enviar=envio, agora=lambda: DE_DIA
    )

    assert [t for _, t in envio.enviados] == ["Perfeito!", "Você trabalha registrado?"]
    log = capsys.readouterr().out
    assert f"Falha ao gravar a ficha do lead: RuntimeError {NUMERO_MASCARADO}" in log
    assert "Agente respondeu: 2 balão(ões)" in log


async def test_sem_dado_novo_nao_mexe_na_ficha(banco, ia, envio, atender):
    await atender(banco.gravar_do_lead("Oi"))

    assert banco.fichas == []


async def test_passagem_grava_o_lead_como_escalado(banco, ia, envio, atender):
    await atender(banco.gravar_do_lead("Quero falar com a corretora"))

    assert banco.fichas == [(LEAD, None, "escalado", None)]


async def test_nome_sujo_grava_nutricao_com_restricao_nome(banco, ia, envio, atender):
    await atender(banco.gravar_do_lead("Meu nome está sujo"))

    assert banco.passagens[0][1] == "name_restriction"
    assert banco.fichas == [(LEAD, None, "nutricao", "restricao_nome")]


async def test_passagem_pela_ia_grava_a_ficha_e_depois_o_status(banco, envio):
    banco.gravar_do_lead("Oi")
    banco.registrar_envio(LEAD, "wamid.antes", "Fica melhor de manhã ou à tarde?")

    class IAQueRegistraEPassa(IAFalsa):
        def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
            chamadas = [
                SimpleNamespace(id="r", type="function", function=SimpleNamespace(name="registrar_lead", arguments='{"vinculo": "clt"}')),
                SimpleNamespace(id="p", type="function", function=SimpleNamespace(name="passar_para_corretora", arguments='{"motivo": "irritado"}')),
            ]
            return SimpleNamespace(content=None, tool_calls=chamadas)

    await processar(banco.gravar_do_lead("Já disse que sou CLT!"), espera=0, llm=IAQueRegistraEPassa(), enviar=envio, agora=lambda: DE_DIA)

    assert banco.fichas == [(LEAD, {"vinculo": "clt"}, None, None), (LEAD, None, "escalado", None)]
    assert banco.passagens == [(LEAD, "irritado", None)]


async def test_falha_ao_gravar_o_status_nao_impede_a_ponte_nem_o_alerta(banco, envio):
    banco.falhar_na_ficha = True
    alerta = AlertaFalso()

    await processar(
        banco.gravar_do_lead("Sou aposentado"), espera=0, llm=IAFalsa(), enviar=envio, agora=lambda: DE_DIA, alertar=alerta
    )

    assert [t for _, t in envio.enviados] == [APRESENTACAO, *ponte(HandoffReason.SPECIAL_CASE)]
    assert alerta.alertas == [(LEAD, "special_case", None)]


async def test_passagem_que_nao_aconteceu_nao_muda_o_status(banco, ia, envio, atender):
    banco.gravar_do_lead("Oi")
    banco.estados[LEAD] = "corretora"
    await atender(banco.gravar_do_lead("Meu nome está sujo"))

    assert banco.fichas == []


# --- métricas do turno (log estruturado) -----------------------------------------------


class IAQueMede:
    """Anota o consumo como o app/llm.py de verdade: uma linha por chamada."""

    def __init__(self, *respostas, erro=None):
        self.respostas = list(respostas)
        self.erro = erro
        self.chamadas = 0

    def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
        from app import metricas

        self.chamadas += 1
        if self.erro is not None:
            metricas.anotar_chamada("modelo-x", 0, 0, 20)
            raise self.erro
        metricas.anotar_chamada("modelo-x", 1000 * self.chamadas, 50, 300)
        return self.respostas[min(self.chamadas, len(self.respostas)) - 1]


def consulta_regioes():
    chamada = SimpleNamespace(id="1", type="function", function=SimpleNamespace(name="consultar_regioes", arguments="{}"))
    return SimpleNamespace(content=None, tool_calls=[chamada])


def ja_conversando(banco):
    banco.gravar_do_lead("Oi")
    banco.registrar_envio(LEAD, "wamid.antes", "Você já fez análise de crédito?")


async def test_turno_soma_todas_as_chamadas_a_ia(banco, envio, capsys, monkeypatch):
    monkeypatch.setenv("LLM_PRICE_INPUT_PER_MILLION", "0.15")
    monkeypatch.setenv("LLM_PRICE_OUTPUT_PER_MILLION", "0.60")
    ja_conversando(banco)
    ia = IAQueMede(consulta_regioes(), SimpleNamespace(content="Tem sim em Interlagos! 😊", tool_calls=None))

    await processar(banco.gravar_do_lead("Tem algo em Interlagos?"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert banco.turnos == [
        {
            "telefone": LEAD,
            "modelo": "modelo-x",
            "chamadas": 2,
            "tokens": (3000, 100),
            "latencia_ms": 600,
            "ferramentas": ["consultar_regioes"],
            "resultado": "respondeu",
            "custo": pytest.approx(0.00051),
            "mensagem": banco.linhas[2].wamid,
        }
    ]
    log = capsys.readouterr().out
    assert (
        "Turno: resultado=respondeu modelo=modelo-x chamadas_ia=2 tokens_entrada=3000 tokens_saida=100 "
        f"latencia_ms=600 ferramentas=consultar_regioes custo=0.000510 {NUMERO_MASCARADO}"
    ) in log


async def test_sem_precos_o_custo_do_turno_e_nulo(banco, envio, capsys, monkeypatch):
    monkeypatch.delenv("LLM_PRICE_INPUT_PER_MILLION", raising=False)
    monkeypatch.delenv("LLM_PRICE_OUTPUT_PER_MILLION", raising=False)
    ja_conversando(banco)
    ia = IAQueMede(SimpleNamespace(content="Perfeito!", tool_calls=None))

    await processar(banco.gravar_do_lead("Primeiro contato"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert banco.turnos[0]["custo"] is None
    assert "ferramentas=- custo=-" in capsys.readouterr().out


async def test_log_do_turno_nao_leva_texto_nem_valores(banco, envio, capsys):
    ja_conversando(banco)
    registro = SimpleNamespace(
        content="Perfeito!",
        tool_calls=[SimpleNamespace(id="r", type="function", function=SimpleNamespace(name="registrar_lead", arguments='{"renda_bruta": 4321}'))],
    )

    await processar(banco.gravar_do_lead("Ganho 4321 no Grajaú"), espera=0, llm=IAQueMede(registro), enviar=envio, agora=lambda: DE_DIA)

    linha = next(l for l in capsys.readouterr().out.splitlines() if l.startswith("Turno:"))
    assert "ferramentas=registrar_lead" in linha
    assert "4321" not in linha and "Grajaú" not in linha and "Perfeito" not in linha
    assert LEAD not in linha and NUMERO_MASCARADO in linha


async def test_limite_do_provedor_registra_o_turno(banco, envio):
    from app.llm import LimiteDoProvedor

    ia = IAQueMede(erro=LimiteDoProvedor("limite_de_requisicoes", 429, 2))
    banco.ja_abriu()

    await processar(banco.gravar_do_lead("Oi"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert envio.enviados == []
    (turno,) = banco.turnos
    assert (turno["resultado"], turno["chamadas"], turno["tokens"], turno["modelo"]) == ("limite_do_provedor", 1, (0, 0), "modelo-x")


async def test_erro_da_ia_registra_o_turno_como_erro(banco, envio):
    from app.llm import RespostaIncompleta

    banco.ja_abriu()
    await processar(
        banco.gravar_do_lead("Oi"), espera=0, llm=IAQueMede(erro=RespostaIncompleta("length")), enviar=envio, agora=lambda: DE_DIA
    )

    assert [t["resultado"] for t in banco.turnos] == ["erro"]


async def test_passagem_de_entrada_e_um_turno_sem_ia(banco, ia, envio, atender):
    await atender(banco.gravar_do_lead("Sou aposentado"))

    (turno,) = banco.turnos
    assert (turno["resultado"], turno["chamadas"], turno["modelo"]) == ("passou", 0, None)
    assert ia.chamadas == []


async def test_resposta_que_nao_sai_e_turno_descartado(banco, envio):
    ja_conversando(banco)

    class IAComMensagemNoMeio(IAQueMede):
        def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None):
            banco.gravar_do_lead("Esqueci de falar")
            return super().chamar(mensagens, ferramentas, escolha_ferramenta)

    ia = IAComMensagemNoMeio(SimpleNamespace(content="Perfeito!", tool_calls=None))
    await processar(banco.gravar_do_lead("Primeiro contato"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    assert envio.enviados == []
    assert [(t["resultado"], t["chamadas"]) for t in banco.turnos] == [("descartado", 1)]


async def test_desistencia_antes_da_ia_nao_e_turno(banco, ia, envio, atender):
    banco.ligado = False
    await atender(banco.gravar_do_lead("Oi"))
    banco.ligado = True
    await atender(banco.gravar_do_lead("Oi"), agora=DE_NOITE)

    assert banco.turnos == []


async def test_falha_ao_registrar_o_turno_nao_impede_a_resposta(banco, envio, capsys):
    ja_conversando(banco)
    banco.falhar_no_turno = True

    await processar(
        banco.gravar_do_lead("Primeiro contato"),
        espera=0,
        llm=IAQueMede(SimpleNamespace(content="Perfeito!", tool_calls=None)),
        enviar=envio,
        agora=lambda: DE_DIA,
    )

    assert [t for _, t in envio.enviados] == ["Perfeito!"]
    log = capsys.readouterr().out
    # O log do turno sai antes do banco: fica mesmo com a gravação falhando.
    assert "Turno: resultado=respondeu" in log
    assert f"Falha ao registrar o turno: RuntimeError {NUMERO_MASCARADO}" in log


async def test_preco_invalido_no_meio_do_caminho_nao_impede_a_resposta(banco, envio, capsys, monkeypatch):
    monkeypatch.setenv("LLM_PRICE_INPUT_PER_MILLION", "0.15")
    monkeypatch.delenv("LLM_PRICE_OUTPUT_PER_MILLION", raising=False)
    ja_conversando(banco)

    await processar(
        banco.gravar_do_lead("Primeiro contato"),
        espera=0,
        llm=IAQueMede(SimpleNamespace(content="Perfeito!", tool_calls=None)),
        enviar=envio,
        agora=lambda: DE_DIA,
    )

    assert [t for _, t in envio.enviados] == ["Perfeito!"]
    assert f"Falha ao registrar o turno: RuntimeError {NUMERO_MASCARADO}" in capsys.readouterr().out


# --- lead que escreveu fora do horário (boas-vindas não é resposta) -------------------


def _pendente_noturno(mensagem: Mensagem, boas_vindas: bool) -> Pendente:
    return Pendente(mensagem.telefone, None, DE_NOITE, DE_NOITE, mensagem.wamid, 1, boas_vindas)


async def test_ligar_de_manha_retoma_quem_recebeu_a_boas_vindas_sem_desculpa(banco, envio):
    banco.relogio = DE_NOITE
    mensagem = banco.gravar_do_lead("tem apartamento em Interlagos?")
    await processar(mensagem, espera=0, llm=IAFalsa(), enviar=envio, agora=lambda: DE_NOITE)
    assert envio.enviados == [(LEAD, BOAS_VINDAS)]

    ia = IAFalsa("Tem sim em Interlagos! 😊")
    await retomar([_pendente_noturno(mensagem, True)], espaco=0, espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    # Sem DESCULPA e sem a apresentação: a boas-vindas já apresentou o agente.
    # A abertura sai sem IA; a pergunta da noite fica para o turno seguinte.
    assert ia.chamadas == []
    assert envio.enviados[1:] == [(LEAD, b) for b in roteiro.abertura(None, DE_DIA, depois_da_boas_vindas=True)]


async def test_desligado_sem_boas_vindas_retoma_com_desculpa(banco, envio):
    banco.linhas.append(Linha(LEAD, "wamid.agente.antes", "agente", "text", "Oi!", DE_DIA))
    mensagem = banco.gravar_do_lead("tem em Interlagos?")

    await retomar(
        [_pendente_noturno(mensagem, False)], espaco=0, espera=0, llm=IAFalsa("Maravilha!"), enviar=envio, agora=lambda: DE_DIA
    )

    assert envio.enviados == [(LEAD, DESCULPA), (LEAD, "Maravilha!")]


async def test_retomada_de_conversa_ja_respondida_nao_responde_de_novo(banco, envio, capsys):
    mensagem = banco.gravar_do_lead("tem em Interlagos?")
    pendente = _pendente_noturno(mensagem, False)
    # LIGAR e a retomada da manhã pegaram a mesma conversa.
    await retomar([pendente], espaco=0, espera=0, llm=IAFalsa("Maravilha!"), enviar=envio, agora=lambda: DE_DIA)
    await retomar([pendente], espaco=0, espera=0, llm=IAFalsa("De novo!"), enviar=envio, agora=lambda: DE_DIA)

    assert "De novo!" not in [t for _, t in envio.enviados]
    assert f"retomada de conversa que já teve resposta, nada enviado {NUMERO_MASCARADO}" in capsys.readouterr().out


def test_separar_novas_nao_conta_a_boas_vindas_como_resposta():
    antes = Registro("agente", "text", "Oi!", "w0")
    l1 = Registro("lead", "text", "tem em Interlagos?", "w1")
    bv = Registro("agente", "text", BOAS_VINDAS, "w2")
    l2 = Registro("lead", "text", "e no Grajaú?", "w3")

    # Retomada pela única mensagem da noite, com a boas-vindas depois dela.
    assert separar_novas([antes, l1, bv], "w1") == ([antes, bv], [l1])
    # Escreveu de novo depois da boas-vindas: as duas são novas.
    assert separar_novas([antes, l1, bv, l2], "w3") == ([antes, bv], [l1, l2])


# --- retomada da manhã (ADR 0007) -----------------------------------------------------

SEIS_E_UM = datetime(2026, 12, 15, 6, 1, tzinfo=SAO_PAULO)
HOJE = SEIS_E_UM.date()


@pytest.fixture
def manha(monkeypatch):
    """Processo recém-acordado, em produção."""
    monkeypatch.setattr(atendimento, "_manha_resolvida", None)
    monkeypatch.setenv("AGENTE_MODO", "producao")
    for variavel in ("NUMEROS_LIBERADOS", "ALERTA_REMETENTE", "WHATSAPP_NUMERO_EMPRESA"):
        monkeypatch.delenv(variavel, raising=False)


async def de_manha(envio, agora=SEIS_E_UM):
    await retomar_de_manha(
        agora.date(), agora=lambda: agora, espaco=0, espera=0, llm=IAFalsa("Maravilha!"), enviar=envio
    )


def _abertura_de_manha():
    return roteiro.abertura(None, SEIS_E_UM, depois_da_boas_vindas=True)


def escreveu(banco, quando, telefone=LEAD, boas_vindas=True) -> Pendente:
    """Lead que escreveu em quando e, se boas_vindas, só recebeu a mensagem automática."""
    banco.relogio = quando
    mensagem = banco.gravar_do_lead("tem em Interlagos?", telefone=telefone)
    if boas_vindas:
        banco.registrar_envio(telefone, f"bv.{telefone}", BOAS_VINDAS)
    pendente = Pendente(telefone, None, quando, quando, mensagem.wamid, 1, boas_vindas)
    banco.pendentes += (pendente,)
    return pendente


def test_falta_retomada_so_no_horario_e_ate_resolver_o_dia(manha, monkeypatch):
    assert falta_retomada_da_manha(SEIS_E_UM)
    assert not falta_retomada_da_manha(SEIS_E_UM.replace(hour=5))
    assert not falta_retomada_da_manha(SEIS_E_UM.replace(hour=21))

    monkeypatch.setattr(atendimento, "_manha_resolvida", HOJE)
    assert not falta_retomada_da_manha(SEIS_E_UM)
    assert falta_retomada_da_manha(SEIS_E_UM + timedelta(days=1))


async def test_de_manha_responde_quem_escreveu_a_noite_uma_vez(banco, envio, manha, capsys):
    escreveu(banco, DE_NOITE)

    await de_manha(envio)
    await de_manha(envio)

    # Recebeu a boas-vindas: a abertura sem a apresentação, e sem desculpa.
    assert envio.enviados == [(LEAD, b) for b in _abertura_de_manha()]
    assert not falta_retomada_da_manha(SEIS_E_UM)
    log = capsys.readouterr().out
    assert log.count("Retomada da manhã: 1 conversa(s)") == 1
    assert LEAD not in log


async def test_de_manha_desligado_nao_responde_e_fica_para_o_ligar(banco, envio, manha, capsys):
    escreveu(banco, DE_NOITE)
    banco.ligado = False

    await de_manha(envio)

    assert envio.enviados == []
    assert banco.manha is None
    assert falta_retomada_da_manha(SEIS_E_UM)  # o próximo evento tenta de novo
    assert "agente desligado, fica para o LIGAR AGENTE" in capsys.readouterr().out


async def test_de_manha_ja_feita_por_outro_processo_ou_ligar(banco, envio, manha):
    escreveu(banco, DE_NOITE)
    banco.manha = HOJE

    await de_manha(envio)

    assert envio.enviados == []
    assert not falta_retomada_da_manha(SEIS_E_UM)


async def test_de_manha_so_quem_o_modo_deixa_responder(banco, envio, manha, monkeypatch):
    monkeypatch.setenv("AGENTE_MODO", "observacao")
    monkeypatch.setenv("NUMEROS_LIBERADOS", OUTRO)
    escreveu(banco, DE_NOITE)
    escreveu(banco, DE_NOITE, telefone=OUTRO)

    await de_manha(envio)

    assert envio.enviados == [(OUTRO, b) for b in _abertura_de_manha()]


async def test_de_manha_deixa_de_fora_quem_passou_de_23h(banco, envio, manha):
    escreveu(banco, SEIS_E_UM - timedelta(hours=23))

    await de_manha(envio)

    assert envio.enviados == []


async def test_de_manha_retoma_quem_escreveu_pouco_antes_das_6h(banco, envio, manha):
    # 5h58: o processamento da própria mensagem só mandou a boas-vindas.
    escreveu(banco, SEIS_E_UM.replace(hour=5, minute=58))

    await de_manha(envio)

    assert envio.enviados == [(LEAD, b) for b in _abertura_de_manha()]


@pytest.mark.parametrize("hora, minuto, segundo", [(6, 0, 30), (5, 59, 56)])
async def test_de_manha_nao_toma_a_vez_de_quem_o_proprio_processamento_responde(
    banco, envio, manha, hora, minuto, segundo
):
    # 5h59m56s mais a espera de 6 s já cai no horário.
    escreveu(banco, SEIS_E_UM.replace(hour=hora, minute=minuto, second=segundo), boas_vindas=False)

    await de_manha(envio)

    assert envio.enviados == []


async def test_falha_no_banco_de_manha_vai_para_o_log_e_tenta_de_novo(banco, envio, manha, monkeypatch, capsys):
    def falhar(*_):
        raise RuntimeError(f"banco fora do ar {LEAD}")

    monkeypatch.setattr(repositorio, "executar", falhar)

    await de_manha(envio)

    assert falta_retomada_da_manha(SEIS_E_UM)
    assert capsys.readouterr().out.strip() == "Falha na retomada da manhã: RuntimeError"


async def test_retomada_de_primeiro_contato_poe_a_desculpa_dentro_da_abertura(banco, envio):
    mensagem = banco.gravar_do_lead("Oi, vi o anúncio")
    ia = IAFalsa()

    await retomar([_pendente_noturno(mensagem, False)], espaco=0, espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    abertura = roteiro.abertura(None, DE_DIA)
    assert ia.chamadas == []
    assert [t for _, t in envio.enviados] == [*abertura[:-1], DESCULPA, abertura[-1]]


# --- conversa longa: o corte do histórico não esconde a explicação ---------------


async def test_conversa_longa_nao_repete_a_explicacao(banco, envio, monkeypatch):
    # Mais de 30 mensagens depois da explicação: ela fica fora do corte que vai
    # para a IA, mas a conversa inteira vem do banco e a pergunta 3 da IA não
    # vira a explicação de novo.
    monkeypatch.setenv("LLM_MAX_HISTORY_MESSAGES", "30")
    banco.ja_abriu()
    for i, balao in enumerate(roteiro.explicacao()):
        banco.registrar_envio(LEAD, f"explicacao{i}", balao)
    for i in range(17):
        banco.gravar_do_lead(f"conversa {i}")
        banco.registrar_envio(LEAD, f"resposta{i}", f"resposta {i}")
    pergunta_3 = "Desculpa, não entendi: é só no seu nome ou vai juntar a renda com mais alguém?"
    ia = IAFalsa(pergunta_3)

    await processar(banco.gravar_do_lead("hã?"), espera=0, llm=ia, enviar=envio, agora=lambda: DE_DIA)

    (chat,) = ia.chamadas
    assert len(chat) == 32  # sistema, 30 do histórico e a nova
    assert not any(m["content"] == roteiro.explicacao()[0] for m in chat)
    assert [t for _, t in envio.enviados] == [pergunta_3]
