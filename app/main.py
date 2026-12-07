from fastapi import FastAPI

app = FastAPI(title="Agente Branca Corretora")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}