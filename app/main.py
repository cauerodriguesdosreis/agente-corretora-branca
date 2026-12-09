from fastapi import FastAPI
from app.webhook import router as webhook_router

app = FastAPI(title="Agente Branca Corretora")

app.include_router(webhook_router)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}