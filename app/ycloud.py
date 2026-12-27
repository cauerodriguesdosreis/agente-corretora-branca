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

from app import janela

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
    return await _enviar(para, {"type": "text", "text": {"body": texto}}, transport, remetente)


async def enviar_modelo(
    para: str,
    nome: str,
    variaveis: list[str],
    idioma: str = "pt_BR",
    transport: httpx.AsyncBaseTransport | None = None,
    remetente: str | None = None,
) -> str:
    """Envia um modelo aprovado pela Meta, com as variáveis do corpo na ordem ({{1}}, {{2}}...).

    Modelo chega mesmo fora da janela de 24 h, ao contrário do texto livre.
    """
    corpo = {
        "type": "template",
        "template": {
            "name": nome,
            "language": {"code": idioma},
            "components": [{"type": "body", "parameters": [{"type": "text", "text": v} for v in variaveis]}],
        },
    }
    return await _enviar(para, corpo, transport, remetente)


async def _enviar(
    para: str, conteudo: dict, transport: httpx.AsyncBaseTransport | None, remetente: str | None
) -> str:
    config = ler_configuracao()
    # Antes do envio: se ele falhar, a retomada ainda precisa de janela para tentar de novo.
    janela.abrir(janela.ATIVIDADE_SEGUNDOS)
    async with httpx.AsyncClient(timeout=TIMEOUT_SEGUNDOS, transport=transport) as cliente:
        resposta = await cliente.post(
            URL_ENVIO,
            headers={"X-API-Key": config.api_key},
            json={"from": remetente or config.numero_empresa, "to": para, **conteudo},
        )
    resposta.raise_for_status()
    dados = resposta.json()
    # O envio direto traz o wamid. Se um dia vier sem, o id da YCloud ainda é
    # único e serve de chave para não perder o registro do que foi enviado.
    return dados.get("wamid") or dados["id"]
