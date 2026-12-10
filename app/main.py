from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.webhook import router as webhook_router, segredo_do_webhook
from app.saude import router as saude_router
from app.repositorio import url_do_banco


@asynccontextmanager
async def lifespan(app: FastAPI):
    segredo_do_webhook()  # sem o segredo, o servidor nem sobe
    # Sem banco também não: o webhook aceitaria mensagens que não consegue
    # guardar. Falhando aqui, o Render mantém a versão anterior no ar.
    url_do_banco()
    yield

app = FastAPI(title="Agente Branca Corretora", lifespan=lifespan)

app.include_router(webhook_router)
app.include_router(saude_router)

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}