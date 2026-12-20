"""Kill switch (ADR 0007): comandos PARAR AGENTE, LIGAR AGENTE e STATUS AGENTE.

Só texto, sem banco: reconhece o comando e monta a confirmação. Quem aplica é
repositorio.aplicar_comando, e quem orquestra é o webhook, que trata o
comando antes da trava de elegibilidade e não grava nada dele em leads,
mensagens ou conversas.

Quem pode mandar comando é decidido por elegibilidade.pode_comandar
(ALERTA_NUMERO ou NUMEROS_LIBERADOS). De outro número, o mesmo texto é uma
mensagem comum.
"""

import re
from collections.abc import Sequence
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import Enum

from app.eventos import Mensagem
from app.elegibilidade import Configuracao, pode_comandar
from app.guardrails import SAO_PAULO, within_service_hours


class Comando(str, Enum):
    PARAR = "parar"
    LIGAR = "ligar"
    STATUS = "status"


# Só o texto exato, depois de normalizado: "não quero parar agente" é
# conversa, não comando. Um lead que escrevesse "parar agente" no meio de
# uma frase não pode desligar nada (e nem pode, por não estar autorizado).
_COMANDOS = {
    "PARAR AGENTE": Comando.PARAR,
    "LIGAR AGENTE": Comando.LIGAR,
    "STATUS AGENTE": Comando.STATUS,
}

_PONTUACAO = re.compile(r"[^\w\s]|_")
_ESPACOS = re.compile(r"\s+")

DESLIGADO = "Agente desligado ✅ Ele não responde mais ninguém até você mandar LIGAR AGENTE."
LIGADO = "Agente ligado ✅"
JA_LIGADO = "O agente já estava ligado ✅"

# Conversa que escreveu há mais tempo que isso fica com a corretora: passadas
# 24 h da última mensagem do lead, o WhatsApp só aceita modelo aprovado pela
# Meta. Uma hora de folga cobre a fila da retomada e a espera de cada uma.
JANELA_DA_RETOMADA = timedelta(hours=23)
# Com o agente ligado, conversa sem resposta há menos que isso ainda está
# na espera de 6 s ou com a IA pensando: não é pendente.
FOLGA_COM_AGENTE_LIGADO = timedelta(minutes=5)
# A lista vai num balão do WhatsApp: longa demais, ela não lê.
MAX_NA_LISTA = 10
MAX_NOME = 30


@dataclass(frozen=True)
class Pendente:
    """Conversa com o agente cuja última mensagem é do lead: ninguém respondeu."""

    telefone: str
    nome: str | None
    # Primeira mensagem do lead depois da última resposta: desde quando espera.
    desde: datetime
    # Última mensagem do lead: dela contam as 24 h do WhatsApp, e é por ela
    # que a retomada responde (a mais nova responde, como no atendimento).
    ultima_em: datetime
    ultima_wamid: str
    quantidade: int
    # Recebeu a boas-vindas de fora do horário depois da última resposta: a
    # retomada responde sem pedir desculpa, porque ele não ficou no vácuo.
    boas_vindas: bool = False


def normalizar(texto: str) -> str:
    """Maiúsculas, sem acento, sem pontuação e com os espaços colapsados."""
    sem_acento = "".join(
        c for c in unicodedata.normalize("NFKD", texto) if not unicodedata.combining(c)
    )
    # Pontuação vira espaço, e não some: "parar-agente" fica "PARAR AGENTE".
    return _ESPACOS.sub(" ", _PONTUACAO.sub(" ", sem_acento)).strip().upper()


def ler_comando(texto: str | None) -> Comando | None:
    if not texto:
        return None
    return _COMANDOS.get(normalizar(texto))


def comando_autorizado(mensagem: Mensagem, config: Configuracao) -> Comando | None:
    """O comando da mensagem, se for um comando de quem pode mandá-lo; senão None.

    Só mensagem de texto recebida: o eco é a corretora escrevendo para
    outra pessoa pelo app, e o "PARAR AGENTE" dele não é para o agente.
    """
    if mensagem.autor != "lead" or mensagem.tipo != "text":
        return None
    comando = ler_comando(mensagem.texto)
    if comando is None or not pode_comandar(mensagem.telefone, config):
        return None
    return comando


def dentro_da_janela(pendente: Pendente, agora: datetime) -> bool:
    return agora - pendente.ultima_em < JANELA_DA_RETOMADA


def parados(pendentes: Sequence[Pendente], agora: datetime) -> list[Pendente]:
    """Com o agente ligado, só as paradas há mais de 5 min são falha; as outras estão na espera normal."""
    return [p for p in pendentes if agora - p.ultima_em >= FOLGA_COM_AGENTE_LIGADO]


def confirmacao(
    comando: Comando,
    ligado: bool,
    desde: datetime,
    pendentes: Sequence[Pendente] = (),
    agora: datetime | None = None,
    ja_ligado: bool = False,
) -> str:
    """Texto fixo que volta para quem mandou o comando.

    pendentes: conversas que ninguém respondeu, mais antigas primeiro.
    - LIGAR: as de até 23 h o agente retoma sozinho; as outras ficam com ela.
      ja_ligado (o LIGAR não mudou nada): só as paradas há mais de 5 min.
    - STATUS: lista as que esperam resposta, desligado ou ligado (ligado, só
      as paradas há mais de 5 min, que são falha, e não a espera normal).

    Das 21h às 6h, as que o agente ainda pode responder (até 23 h) ficam
    para as 6h, pela retomada da manhã: nem "já vai responder" nem
    "Responda você". As de mais de 23 h continuam com ela.
    """
    agora = agora or datetime.now(SAO_PAULO)
    noite = not within_service_hours(agora)
    if comando is Comando.PARAR:
        return DESLIGADO

    if comando is Comando.LIGAR:
        if ja_ligado:
            pendentes = parados(pendentes, agora)
        retoma = [p for p in pendentes if dentro_da_janela(p, agora)]
        ficam = [p for p in pendentes if not dentro_da_janela(p, agora)]
        partes = [JA_LIGADO if ja_ligado else LIGADO]
        if retoma:
            partes += [_aviso_de_retomada(len(retoma), noite), _lista(retoma, agora)]
        if ficam:
            partes += [
                f"Passaram de 24h desde a última mensagem, e o WhatsApp não deixa o agente responder "
                f"({_clientes(len(ficam))}). Responda você:",
                _lista(ficam, agora),
            ]
        return "\n\n".join(partes)

    if ligado:
        sem_resposta = parados(pendentes, agora)
        if not sem_resposta:
            return "O agente está ligado."
        if not noite:
            return "\n\n".join(
                [f"O agente está ligado, mas há conversa sem resposta ({_clientes(len(sem_resposta))}). Responda você:",
                 _lista(sem_resposta, agora)]
            )
        de_manha = [p for p in sem_resposta if dentro_da_janela(p, agora)]
        ficam = [p for p in sem_resposta if not dentro_da_janela(p, agora)]
        partes = ["O agente está ligado."]
        if de_manha:
            partes += [_aviso_de_retomada(len(de_manha), noite), _lista(de_manha, agora)]
        if ficam:
            partes += [
                f"Passaram de 24h desde a última mensagem, e o WhatsApp não deixa o agente responder "
                f"({_clientes(len(ficam))}). Responda você:",
                _lista(ficam, agora),
            ]
        return "\n\n".join(partes)

    partes = [f"O agente está desligado desde {_quando(desde, agora)}."]
    if pendentes:
        quando = "a partir das 6h, " if noite else ""
        partes += [
            f"Esperando resposta ({_clientes(len(pendentes))}):",
            _lista(pendentes, agora),
            f"Quando você mandar LIGAR AGENTE, ele responde {quando}quem escreveu nas últimas 24h.",
        ]
    return "\n\n".join(partes)


def _aviso_de_retomada(n: int, noite: bool) -> str:
    if noite:
        return f"Quem ficou esperando vai ser respondido a partir das 6h ({_clientes(n)}):"
    return f"Ele já vai responder quem ficou esperando ({_clientes(n)}):"


def _clientes(n: int) -> str:
    return "1 cliente" if n == 1 else f"{n} clientes"


def _lista(pendentes: Sequence[Pendente], agora: datetime) -> str:
    itens = [
        f"{i}. {_nome(p.nome)} · desde {_quando(p.desde, agora)} · "
        f"{p.quantidade} {'mensagem' if p.quantidade == 1 else 'mensagens'}\n"
        f"https://wa.me/{p.telefone.lstrip('+')}"
        for i, p in enumerate(pendentes[:MAX_NA_LISTA], start=1)
    ]
    if len(pendentes) > MAX_NA_LISTA:
        itens.append(f"e mais {len(pendentes) - MAX_NA_LISTA}")
    return "\n\n".join(itens)


def _nome(nome: str | None) -> str:
    # Nome do perfil do WhatsApp: quem escolhe é o lead, então numa linha só
    # e curto, para não bagunçar a lista.
    limpo = " ".join((nome or "").split())
    if not limpo:
        return "(sem nome)"
    return limpo if len(limpo) <= MAX_NOME else limpo[: MAX_NOME - 1].rstrip() + "…"


def _quando(momento: datetime, agora: datetime) -> str:
    """9h52 se foi hoje; 16/12 às 22h10 se foi outro dia (horário de São Paulo)."""
    local = momento.astimezone(SAO_PAULO)
    hora = f"{local.hour}h{local.minute:02d}"
    if local.date() == agora.astimezone(SAO_PAULO).date():
        return hora
    return f"{local:%d/%m} às {hora}"
