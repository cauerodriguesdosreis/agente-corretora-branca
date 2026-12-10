import os
import httpx
from fastapi import APIRouter

router = APIRouter()

@router.get("/saude/ycloud")
async def saude_ycloud():
    chave = os.environ.get("YCLOUD_API_KEY")
    if not chave:
        return {"ycloud": "sem chave"}
    async with httpx.AsyncClient(timeout=10) as cliente:
        resposta = await cliente.get(
            "https://api.ycloud.com/v2/balance",
            headers={"X-API-Key": chave},
        )
    return {"ycloud": "ok" if resposta.status_code == 200 else f"erro {resposta.status_code}"}