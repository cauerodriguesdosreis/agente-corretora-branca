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
import unicodedata
from datetime import datetime
from enum import Enum

from app.eventos import Mensagem
from app.elegibilidade import Configuracao, pode_comandar
from app.guardrails import SAO_PAULO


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


def confirmacao(comando: Comando, ligado: bool, desde: datetime, pendentes: int = 0) -> str:
    """Texto fixo que volta para quem mandou o comando.

    pendentes: conversas que receberam mensagem do lead enquanto o agente
    estava desligado (só no LIGAR). O agente não responde a elas sozinho.
    """
    if comando is Comando.PARAR:
        return DESLIGADO
    if comando is Comando.LIGAR:
        if pendentes == 0:
            return LIGADO
        if pendentes == 1:
            return (
                f"{LIGADO}\n1 conversa recebeu mensagem enquanto ele estava desligado; "
                "essa você responde"
            )
        return (
            f"{LIGADO}\n{pendentes} conversas receberam mensagem enquanto ele estava "
            "desligado; essas você responde"
        )
    if ligado:
        return "O agente está ligado."
    local = desde.astimezone(SAO_PAULO)
    return f"O agente está desligado desde {local:%d/%m} às {local:%H:%M}."
