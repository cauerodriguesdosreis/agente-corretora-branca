"""Cria as tabelas do agente aplicando db/schema.sql.

Uso:
    DATABASE_URL='postgresql://...' python scripts/criar_tabelas.py

Pode rodar mais de uma vez: o schema só cria o que ainda não existe.
"""

import os
import sys
from pathlib import Path

import psycopg

SCHEMA = Path(__file__).resolve().parent.parent / "db" / "schema.sql"


def aplicar_schema(conexao: psycopg.Connection) -> None:
    # Sem parâmetros, o psycopg manda o arquivo inteiro de uma vez (protocolo
    # simples), então os vários comandos separados por ";" rodam juntos.
    # Numa transação: ou cria tudo, ou nada.
    with conexao.transaction():
        conexao.execute(SCHEMA.read_text(encoding="utf-8"))


def main() -> None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("DATABASE_URL não configurada")
    with psycopg.connect(url, autocommit=True) as conexao:
        aplicar_schema(conexao)
    print("Tabelas prontas: leads, mensagens, conversas, controle_agente, turnos, respostas, andamentos e a view metricas_conversas.")


if __name__ == "__main__":
    main()
