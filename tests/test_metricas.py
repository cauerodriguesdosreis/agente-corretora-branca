"""Métricas do turno: preços, custo e a soma do consumo da IA."""

import pytest

from app import metricas
from app.metricas import Consumo, Precos, anotar_chamada, anotar_ferramenta, ler_precos, medir


def test_sem_precos_o_custo_e_nulo():
    assert ler_precos({}) is None
    assert ler_precos({"LLM_PRICE_INPUT_PER_MILLION": " ", "LLM_PRICE_OUTPUT_PER_MILLION": ""}) is None
    assert Consumo(tokens_entrada=1000, tokens_saida=100).custo(None) is None


def test_precos_por_milhao_de_tokens():
    precos = ler_precos({"LLM_PRICE_INPUT_PER_MILLION": "0.15", "LLM_PRICE_OUTPUT_PER_MILLION": "0,60"})

    assert precos == Precos(0.15, 0.60)
    # 2.000.000 × 0,15 + 500.000 × 0,60, por milhão.
    assert Consumo(tokens_entrada=2_000_000, tokens_saida=500_000).custo(precos) == pytest.approx(0.6)
    assert Consumo(tokens_entrada=1234, tokens_saida=56).custo(precos) == pytest.approx(0.000219)


@pytest.mark.parametrize(
    "ambiente",
    [
        {"LLM_PRICE_INPUT_PER_MILLION": "0.15"},
        {"LLM_PRICE_OUTPUT_PER_MILLION": "0.60"},
        {"LLM_PRICE_INPUT_PER_MILLION": "barato", "LLM_PRICE_OUTPUT_PER_MILLION": "0.60"},
        {"LLM_PRICE_INPUT_PER_MILLION": "-1", "LLM_PRICE_OUTPUT_PER_MILLION": "0.60"},
        {"LLM_PRICE_INPUT_PER_MILLION": "nan", "LLM_PRICE_OUTPUT_PER_MILLION": "0.60"},
        {"LLM_PRICE_INPUT_PER_MILLION": "0.15", "LLM_PRICE_OUTPUT_PER_MILLION": "inf"},
    ],
)
def test_preco_pela_metade_ou_invalido_derruba_a_subida(ambiente):
    with pytest.raises(RuntimeError, match="LLM_PRICE_"):
        ler_precos(ambiente)


def test_soma_todas_as_chamadas_do_turno():
    consumo = Consumo()
    with medir(consumo):
        anotar_chamada("modelo-a", 800, 40, 300)
        anotar_ferramenta("consultar_regioes")
        anotar_chamada("modelo-a", 950, 60, 450)

    assert consumo == Consumo("modelo-a", 2, 1750, 100, 750, ["consultar_regioes"])


def test_fora_de_medir_nada_e_anotado():
    consumo = Consumo()
    with medir(consumo):
        pass
    anotar_chamada("modelo-a", 800, 40, 300)
    anotar_ferramenta("consultar_regioes")

    assert consumo == Consumo()


def test_resultados_batem_com_o_schema_sql():
    from pathlib import Path

    schema = (Path(metricas.__file__).parent.parent / "db" / "schema.sql").read_text(encoding="utf-8")
    assert ", ".join(f"'{r}'" for r in metricas.RESULTADOS) in schema
