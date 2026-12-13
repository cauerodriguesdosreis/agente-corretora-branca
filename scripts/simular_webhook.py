"""Manda para o webhook uma mensagem recebida, no formato da YCloud, de um número liberado.

Uso:
    YCLOUD_WEBHOOK_SECRET=... NUMEROS_LIBERADOS=+55... \\
        python scripts/simular_webhook.py https://<app>.onrender.com [--texto "Oi"] [--numero +55...]

A URL pode ser a base do servidor (o caminho /webhook/ycloud é acrescentado)
ou a rota completa. O segredo precisa ser o mesmo configurado no servidor de
destino, e o número precisa estar em NUMEROS_LIBERADOS lá também.

O evento é assinado como a rota valida (app/webhook.py): cabeçalho
YCloud-Signature "t=<ts>,s=<hmac>", com HMAC-SHA256 de "<ts>.<corpo cru>".
Cada execução gera um wamid novo, então o servidor trata como mensagem nova.

ATENÇÃO: contra o Render, é uma mensagem de verdade para o servidor. Ela é
gravada no banco de produção e, se o modo deixar responder a esse número e
for horário de atendimento, o agente chama a IA e ENVIA a resposta pelo
WhatsApp para o número liberado.
"""

import argparse
import hashlib
import hmac
import json
import os
import re
import sys
import time
import uuid
from datetime import datetime, timezone
from urllib.parse import urlsplit

import httpx

ROTA = "/webhook/ycloud"
_E164 = re.compile(r"\+[1-9]\d{7,14}")


def mascarar(telefone: str) -> str:
    # Igual a app/elegibilidade.mascarar, sem importar o app.
    return f"{telefone[:6]}****{telefone[-4:]}" if len(telefone) >= 13 else "****"


def montar_evento(numero: str, texto: str, numero_empresa: str) -> dict:
    agora = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    sufixo = uuid.uuid4().hex
    # Mesmo formato de tests/exemplos_ycloud/inbound_texto.json.
    return {
        "id": f"evt_simulado_{sufixo[:16]}",
        "type": "whatsapp.inbound_message.received",
        "apiVersion": "v2",
        "createTime": agora,
        "whatsappInboundMessage": {
            "id": f"simulado{sufixo[:16]}",
            "wamid": f"wamid.SIMULADO.{sufixo}",
            "wabaId": "WABA-ID",
            "from": numero,
            "customerProfile": {"name": "Teste simulador"},
            "to": numero_empresa,
            "sendTime": agora,
            "type": "text",
            "text": {"body": texto},
        },
    }


def assinar(corpo: bytes, segredo: str, momento: int | None = None) -> str:
    t = str(int(time.time()) if momento is None else momento)
    s = hmac.new(segredo.encode(), t.encode() + b"." + corpo, hashlib.sha256).hexdigest()
    return f"t={t},s={s}"


def url_da_rota(url: str) -> str:
    caminho = urlsplit(url).path
    if caminho in ("", "/"):
        return url.rstrip("/") + ROTA
    return url


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("url", help="URL do servidor (ex.: https://<app>.onrender.com)")
    parser.add_argument("--texto", default="Oi, teste do simulador de webhook")
    parser.add_argument("--numero", help="número liberado (E.164); padrão: o primeiro de NUMEROS_LIBERADOS")
    args = parser.parse_args()

    segredo = (os.environ.get("YCLOUD_WEBHOOK_SECRET") or "").strip()
    if not segredo:
        print("YCLOUD_WEBHOOK_SECRET não configurada")
        return 1
    liberados = [n.strip() for n in (os.environ.get("NUMEROS_LIBERADOS") or "").split(",") if n.strip()]
    numero = args.numero or (liberados[0] if liberados else "")
    if not _E164.fullmatch(numero):
        print("Número ausente ou fora do E.164: passe --numero ou configure NUMEROS_LIBERADOS")
        return 1
    if numero not in liberados:
        print("O número precisa estar em NUMEROS_LIBERADOS (aqui e no servidor)")
        return 1
    numero_empresa = (os.environ.get("WHATSAPP_NUMERO_EMPRESA") or "BUSINESS-PHONE-NUMBER").strip()

    evento = montar_evento(numero, args.texto, numero_empresa)
    corpo = json.dumps(evento, ensure_ascii=False).encode()
    destino = url_da_rota(args.url)
    resposta = httpx.post(
        destino,
        content=corpo,
        headers={"Content-Type": "application/json", "YCloud-Signature": assinar(corpo, segredo)},
        # O free tier do Render dorme: a primeira requisição pode levar quase 1 min.
        timeout=90,
    )
    wamid = evento["whatsappInboundMessage"]["wamid"]
    print(f"POST {destino} -> {resposta.status_code}  wamid={wamid}  de={mascarar(numero)}")
    return 0 if resposta.status_code == 200 else 1


if __name__ == "__main__":
    sys.exit(main())
