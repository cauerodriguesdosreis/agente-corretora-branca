from fastapi import FastAPI
from app.webhook import router as webhook_router
from app.saude import router as saude_router


app = FastAPI(title="Agente Branca Corretora")

app.include_router(webhook_router)
app.include_router(saude_router)

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}