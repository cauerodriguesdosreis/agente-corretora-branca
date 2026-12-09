from fastapi import APIRouter, Request, Response

router = APIRouter()

@router.post("/webhook/ycloud")
async def receber_evento_ycloud(request: Request):
    corpo_cru = await request.body()
    assinatura = request.headers.get("YCloud-Signature")
    print(f"Recebi {len(corpo_cru)} bytes | assinatura presente: {assinatura is not None}")
    return Response(status_code=200)