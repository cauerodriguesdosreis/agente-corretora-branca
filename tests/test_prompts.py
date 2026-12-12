"""Prompt de sistema carregado do arquivo."""

from app.prompts import prompt_do_sistema


def test_prompt_do_sistema_carrega_o_arquivo():
    texto = prompt_do_sistema()
    assert texto.startswith("# Quem você é")
    assert "Corretora Branca" in texto
