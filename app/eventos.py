"""Transforma o JSON dos webhooks da YCloud nos dados que o agente guarda.

Só lê o JSON, sem banco (o banco fica em app/repositorio.py). Assim dá para
testar com os exemplos da documentação da YCloud sem subir PostgreSQL.

Formato dos eventos:
https://docs.ycloud.com/reference/whatsapp-inbound-message-webhook-examples
https://docs.ycloud.com/reference/whatsapp-business-app-sent-message-sync-webhook-examples
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from app.privacidade import remover_cpf

# Mensagem que o lead mandou para o número da corretora.
MENSAGEM_DO_LEAD = "whatsapp.inbound_message.received"
# Mensagem que a corretora mandou pelo app do WhatsApp Business (Coexistence).
ECO_DA_CORRETORA = "whatsapp.smb.message.echoes"

# Só esses dois tipos viram Mensagem; qualquer outro é ignorado sem salvar.
# Isso inclui de propósito o histórico do app (whatsapp.smb.history) e a
# sincronização de contatos: no número principal eles trazem anos de conversas
# pessoais e de clientes antigos (ADR 0006). A lista é do que entra, e não do
# que sai, para que um tipo novo da YCloud também fique de fora até alguém
# decidir tratá-lo.

# Reação (👍 numa mensagem) fica gravada, mas não é fala do lead: não pede
# resposta, não entra no histórico da IA e não conta como a mensagem mais
# nova do lead, senão desbancaria a pergunta que ele acabou de mandar.
TIPO_REACAO = "reaction"

# Mídias que podem vir com legenda: a legenda é o texto que a pessoa escreveu.
TIPOS_COM_LEGENDA = ("image", "video", "document")


@dataclass(frozen=True)
class Mensagem:
    wamid: str
    # Sempre o número do lead, também quando quem escreveu foi a corretora:
    # a conversa é identificada pelo lead, não por quem falou.
    telefone: str
    autor: Literal["lead", "corretora"]
    tipo: str
    texto: str | None
    nome: str | None
    origem_anuncio: dict[str, Any] | None
    # sendTime da YCloud: hora em que a mensagem foi enviada no WhatsApp.
    # Usamos ela, e não a hora de chegada do webhook, porque a YCloud reenvia
    # eventos que falharam e um reenvio atrasado bagunçaria a ordem da conversa.
    recebida_em: datetime | None
    # Número da corretora nessa mensagem: "to" na do lead, "from" no eco. A
    # resposta a um comando (app/controle.py) sai dele, porque o comando pode
    # chegar no número principal ou no de ALERTA_REMETENTE.
    numero_empresa: str | None = None


def ler_evento(evento: Any) -> Mensagem | None:
    """Lê um evento da YCloud. Devolve None quando não é mensagem que guardamos.

    Ler não é guardar: se a mensagem pode ser salva quem decide é a trava de
    elegibilidade (app/elegibilidade.py).
    """
    if not isinstance(evento, dict):
        return None

    tipo_evento = evento.get("type")
    if tipo_evento == MENSAGEM_DO_LEAD:
        dados = evento.get("whatsappInboundMessage")
        autor = "lead"
        campo_do_lead, campo_da_empresa = "from", "to"  # o lead escreveu: o número dele vem em "from"
    elif tipo_evento == ECO_DA_CORRETORA:
        dados = evento.get("whatsappMessage")
        autor = "corretora"
        campo_do_lead, campo_da_empresa = "to", "from"  # a corretora escreveu: o lead é o destinatário
    else:
        return None

    if not isinstance(dados, dict):
        return None

    wamid = dados.get("wamid")
    telefone = dados.get(campo_do_lead)
    # A YCloud pode omitir o número quando o usuário usa só nome de usuário
    # (BSUID). Sem telefone não há como ligar a mensagem a um lead no schema
    # atual, então o evento é ignorado (o webhook registra isso no log).
    if not wamid or not telefone:
        return None

    tipo = dados.get("type") or "desconhecido"
    perfil = dados.get("customerProfile") or {}
    referral = dados.get("referral")

    return Mensagem(
        wamid=wamid,
        telefone=telefone,
        autor=autor,
        tipo=tipo,
        texto=_texto(dados, tipo),
        nome=perfil.get("name") or None,
        origem_anuncio=referral if isinstance(referral, dict) and referral else None,
        recebida_em=_data(dados.get("sendTime")),
        numero_empresa=dados.get(campo_da_empresa) or None,
    )


def _texto(dados: dict[str, Any], tipo: str) -> str | None:
    # O CPF sai já na leitura: daqui em diante (banco, IA, log) ninguém o vê.
    texto = _texto_original(dados, tipo)
    return remover_cpf(texto) if texto else None


def _texto_original(dados: dict[str, Any], tipo: str) -> str | None:
    if tipo == "text":
        return (dados.get("text") or {}).get("body") or None
    if tipo in TIPOS_COM_LEGENDA:
        return (dados.get(tipo) or {}).get("caption") or None
    # Áudio, figurinha, localização etc.: sem texto. O tipo já fica salvo, e o
    # conteúdo da mídia não é guardado (o link da YCloud expira em 30 dias).
    return None


def _data(valor: Any) -> datetime | None:
    if not isinstance(valor, str):
        return None
    try:
        return datetime.fromisoformat(valor)  # aceita o "Z" no fim (Python 3.11+)
    except ValueError:
        return None
