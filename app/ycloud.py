"""Envio de mensagens de texto pela API da YCloud.

Usa o envio direto (POST /v2/whatsapp/messages/sendDirectly), e não a fila
(POST /v2/whatsapp/messages): o direto devolve o wamid na resposta, e o
agente grava cada balão com ele. Com a fila o wamid só chega depois, por
webhook ou consulta.
https://docs.ycloud.com/api-reference/whatsapp-messages/send-a-message-directly

Variáveis de ambiente:
- YCLOUD_API_KEY: chave da API.
- WHATSAPP_NUMERO_EMPRESA: número principal da corretora em E.164, o "from".
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

import httpx

URL_ENVIO = "https://api.ycloud.com/v2/whatsapp/messages/sendDirectly"
TIMEOUT_SEGUNDOS = 15

E164 = re.compile(r"\+[1-9]\d{7,14}")


@dataclass(frozen=True)
class ConfiguracaoYCloud:
    api_key: str
    numero_empresa: str


def ler_configuracao(ambiente: Mapping[str, str] | None = None) -> ConfiguracaoYCloud:
    """Lê as variáveis do envio. Ausente ou fora do E.164 derruba a subida."""
    ambiente = os.environ if ambiente is None else ambiente
    api_key = (ambiente.get("YCLOUD_API_KEY") or "").strip()
    numero = (ambiente.get("WHATSAPP_NUMERO_EMPRESA") or "").strip()
    if not api_key:
        raise RuntimeError("YCLOUD_API_KEY não configurada")
    if not E164.fullmatch(numero):
        raise RuntimeError("WHATSAPP_NUMERO_EMPRESA deve estar em E.164 (ex.: +5511912345678)")
    return ConfiguracaoYCloud(api_key=api_key, numero_empresa=numero)


async def enviar_texto(
    para: str,
    texto: str,
    transport: httpx.AsyncBaseTransport | None = None,
    remetente: str | None = None,
) -> str:
    """Envia um texto e devolve o wamid. Erro HTTP vira exceção (raise_for_status).

    remetente troca o "from" (o alerta pode sair de outro número da YCloud);
    sem ele, sai do WHATSAPP_NUMERO_EMPRESA.
    """
    config = ler_configuracao()
    async with httpx.AsyncClient(timeout=TIMEOUT_SEGUNDOS, transport=transport) as cliente:
        resposta = await cliente.post(
            URL_ENVIO,
            headers={"X-API-Key": config.api_key},
            json={"from": remetente or config.numero_empresa, "to": para, "type": "text", "text": {"body": texto}},
        )
    resposta.raise_for_status()
    dados = resposta.json()
    # O envio direto traz o wamid. Se um dia vier sem, o id da YCloud ainda é
    # único e serve de chave para não perder o registro do que foi enviado.
    return dados.get("wamid") or dados["id"]
