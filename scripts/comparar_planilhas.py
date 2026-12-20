"""Compara as 4 abas das planilhas da corretora com os CSVs de app/dados/ (ADR 0008).

Uso:
    python scripts/comparar_planilhas.py

Lê GOOGLE_SERVICE_ACCOUNT_JSON (e os PLANILHA_*_ID, se houver) do ambiente
ou do .env, mesmo com PLANILHAS_ATIVAS false: serve para conferir antes de
ligar. Só as colunas que o agente usa entram na comparação. Mostra o
conteúdo das planilhas no terminal; não rode no Render.

Saída 0 quando é tudo igual; 1 quando difere ou não deu para ler.
"""

import difflib
import sys
from pathlib import Path

# Rodando como "python scripts/comparar_planilhas.py", a raiz do repo não está no path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dotenv import load_dotenv  # noqa: E402

from app import fonte_dados, planilhas  # noqa: E402


def comparar(nome: str, csv: list[dict[str, str]], planilha: list[dict[str, str]]) -> list[str]:
    """Linhas que diferem, numeradas como na planilha e no CSV (o cabeçalho é a linha 1)."""
    colunas = fonte_dados.COLUNAS[nome]
    de_csv = [tuple(linha[c] for c in colunas) for linha in csv]
    da_planilha = [tuple(linha[c] for c in colunas) for linha in planilha]
    diferencas = []
    blocos = difflib.SequenceMatcher(a=de_csv, b=da_planilha, autojunk=False).get_opcodes()
    for operacao, i1, i2, j1, j2 in blocos:
        if operacao == "equal":
            continue
        for i in range(i1, i2):
            diferencas.append(f"{nome}: só no CSV, linha {i + 2}: {' | '.join(de_csv[i])}")
        for j in range(j1, j2):
            diferencas.append(f"{nome}: só na planilha, linha {j + 2}: {' | '.join(da_planilha[j])}")
    return diferencas


def main() -> int:
    load_dotenv()
    try:
        config = planilhas.ler_credencial()
    except RuntimeError as erro:
        print(erro)
        return 1
    tabelas, falhas = planilhas.baixar(config)
    csvs = fonte_dados.carregar_csvs()
    diferencas = []
    for nome in fonte_dados.COLUNAS:
        if nome in falhas:
            diferencas.append(f"{nome}: não deu para ler ({falhas[nome]})")
            continue
        try:
            planilha = fonte_dados.validar(nome, tabelas[nome])
        except fonte_dados.DadosInvalidos as erro:
            diferencas.append(f"{nome}: planilha inválida, o agente usaria a versão anterior ({erro})")
            continue
        diferencas.extend(comparar(nome, csvs[nome], planilha))
    if not diferencas:
        print("Planilhas iguais aos CSVs")
        return 0
    print("\n".join(diferencas))
    return 1


if __name__ == "__main__":
    sys.exit(main())
