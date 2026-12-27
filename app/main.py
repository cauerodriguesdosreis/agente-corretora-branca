import asyncio
from contextlib import asynccontextmanager
from fastapi import FastAPI
from app.webhook import router as webhook_router, segredo_do_webhook
from app.saude import router as saude_router
from app.repositorio import url_do_banco
from app.elegibilidade import ler_configuracao
from app.prompts import pontes, prompt_do_sistema, roteiro
from app.roteiro import nomes_proprios
from app import alerta, fonte_dados, llm, metricas, planilhas, retomada, ycloud


@asynccontextmanager
async def lifespan(app: FastAPI):
    segredo_do_webhook()  # sem o segredo, o servidor nem sobe
    # Sem banco também não: o webhook aceitaria mensagens que não consegue
    # guardar. Falhando aqui, o Render mantém a versão anterior no ar.
    url_do_banco()
    # AGENTE_MODO ou NUMEROS_LIBERADOS inválidos também derrubam a subida: a
    # trava do número principal não pode rodar com uma configuração que não
    # é a que a corretora pediu.
    ler_configuracao()
    # Prompt lido uma vez aqui: arquivo ausente ou vazio derruba a subida.
    prompt_do_sistema()
    # Pontes também: motivo sem ponte ou texto que quebra as travas derruba a
    # subida, em vez de a passagem mandar algo errado ou nada.
    pontes()
    # Roteiro inicial (abertura e explicação) e a lista de nomes da abertura:
    # bloco faltando, chave errada ou texto que quebra as travas derruba.
    roteiro()
    nomes_proprios()
    # PLANILHAS_ATIVAS inválida, ou true sem uma credencial válida, derruba a
    # subida: a corretora mudaria a planilha e o agente não veria.
    planilhas.ler_configuracao()
    # CSVs sempre, porque são a reserva: sem eles a IA só diria "vou confirmar".
    fonte_dados.carregar_csvs()
    # Primeira leitura das planilhas. Google fora do ar não derruba: ficam os CSVs.
    fonte_dados.carregar_dados()
    # Sem IA ou sem como enviar, o agente gravaria mensagens que nunca
    # responde: melhor o deploy falhar e a versão anterior continuar no ar.
    llm.ler_configuracao()
    # Preço é opcional (sem ele, custo nulo), mas só um dos dois ou valor
    # inválido derruba: a conta de custo sairia errada sem ninguém ver.
    metricas.ler_precos()
    ycloud.ler_configuracao()
    # Número errado derruba, e em produção a falta também: a corretora acharia
    # que está recebendo os alertas e não estaria. Em teste, só o aviso no log.
    alerta.conferir_na_subida()
    # Termina as respostas que um processo morto deixou pela metade (ADR 0009).
    vigia = asyncio.create_task(retomada.vigiar())
    try:
        yield
    finally:
        vigia.cancel()
        await asyncio.gather(vigia, return_exceptions=True)

app = FastAPI(title="Agente Branca Corretora", lifespan=lifespan)

app.include_router(webhook_router)
app.include_router(saude_router)

@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}