from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.webhook import router as webhook_router, segredo_do_webhook
from app.saude import router as saude_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    segredo_do_webhook()  # sem o segredo, o servidor nem sobe
    yield

app = FastAPI(title="Agente Branca Corretora", lifespan=lifespan)

app.include_router(webhook_router)
app.include_router(saude_router)

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}