import hashlib
import hmac
import os
import time

from fastapi import APIRouter, HTTPException, Request, Response

router = APIRouter()

TOLERANCIA_SEGUNDOS = 300  # 5 minutos


def assinatura_valida(cabecalho: str | None, corpo_cru: bytes, segredo: str) -> bool:
    if not cabecalho:
        return False
    try:
        partes = dict(item.split("=", 1) for item in cabecalho.split(","))
        t_texto = partes["t"]
        assinatura_recebida = partes["s"]
        t_numero = int(t_texto)
    except (ValueError, KeyError):
        return False

    if abs(time.time() - t_numero) > TOLERANCIA_SEGUNDOS:
        return False

    mensagem = t_texto.encode() + b"." + corpo_cru
    assinatura_esperada = hmac.new(segredo.encode(), mensagem, hashlib.sha256).hexdigest()
    return hmac.compare_digest(assinatura_esperada, assinatura_recebida)

def segredo_do_webhook() -> str:
    segredo = os.environ.get("YCLOUD_WEBHOOK_SECRET")
    if not segredo:
        raise RuntimeError("YCLOUD_WEBHOOK_SECRET não configurado")
    return segredo

@router.post("/webhook/ycloud")
async def receber_evento_ycloud(request: Request):
    corpo_cru = await request.body()
    segredo = segredo_do_webhook()
    if not assinatura_valida(request.headers.get("YCloud-Signature"), corpo_cru, segredo):
        raise HTTPException(status_code=401, detail="assinatura inválida")
    print(f"Evento válido: {len(corpo_cru)} bytes")
    return Response(status_code=200)