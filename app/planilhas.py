"""Leitura das planilhas da corretora no Google Sheets (ADR 0008).

Só rede e configuração: devolve as células como vieram. Quem valida, guarda
em memória e decide o que vale numa falha é app/fonte_dados.py.

Variáveis de ambiente:
- PLANILHAS_ATIVAS: "true" lê do Drive; "false" ou vazia (padrão), dos CSVs.
- GOOGLE_SERVICE_ACCOUNT_JSON: credencial da conta de serviço, o JSON inteiro.
  Obrigatória com PLANILHAS_ATIVAS true. Nunca vai para o log.
- PLANILHA_REGIOES_ID, PLANILHA_PLANTAO_ID e PLANILHA_DOCUMENTOS_ID
  (opcionais): ID de cada planilha; o padrão é a planilha da corretora.
"""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import google.auth.transport.requests
import httpx
from google.auth.exceptions import GoogleAuthError
from google.oauth2 import service_account

ESCOPO = "https://www.googleapis.com/auth/spreadsheets.readonly"
URL_API = "https://sheets.googleapis.com/v4/spreadsheets"
# O lead pode estar esperando esta leitura: melhor desistir logo e responder
# com a última versão boa.
TIMEOUT_SEGUNDOS = 5

# Variável do ID -> (ID padrão, {conjunto de dados: aba}).
PLANILHAS = {
    "PLANILHA_REGIOES_ID": (
        "1I3Bvig24rqo1d7jR5x32MH7_uZ6UiNAGYLZainbIrcE",
        {"regioes.csv": "Regiões"},
    ),
    "PLANILHA_PLANTAO_ID": (
        "1HWOUE7rGYulMRIW5rdXhq3Y5zDs-eDhBNEw7zxgiSAs",
        {"agenda_plantao.csv": "Agenda", "enderecos_plantao.csv": "Endereços"},
    ),
    "PLANILHA_DOCUMENTOS_ID": (
        "1MtwKKyjh3XkcusuQl4J_cSk0TmEBz1mD0jN25yquNek",
        {"documentos.csv": "Documentos"},
    ),
}

Tabela = list[list[str]]


@dataclass(frozen=True)
class ConfiguracaoPlanilhas:
    # repr=False: um print ou traceback com a configuração não expõe a chave.
    credencial: Any = field(repr=False)
    # ID da planilha -> {conjunto de dados: aba}.
    planilhas: dict[str, dict[str, str]]


def ativas(ambiente: Mapping[str, str] | None = None) -> bool:
    ambiente = os.environ if ambiente is None else ambiente
    valor = (ambiente.get("PLANILHAS_ATIVAS") or "false").strip().lower()
    if valor not in ("true", "false"):
        raise RuntimeError("PLANILHAS_ATIVAS deve ser true ou false")
    return valor == "true"


def ler_configuracao(ambiente: Mapping[str, str] | None = None) -> ConfiguracaoPlanilhas | None:
    """None com as planilhas desligadas. Credencial ausente ou inválida derruba a subida."""
    return ler_credencial(ambiente) if ativas(ambiente) else None


def ler_credencial(ambiente: Mapping[str, str] | None = None) -> ConfiguracaoPlanilhas:
    """A configuração mesmo com PLANILHAS_ATIVAS false (scripts/comparar_planilhas.py)."""
    ambiente = os.environ if ambiente is None else ambiente
    bruto = (ambiente.get("GOOGLE_SERVICE_ACCOUNT_JSON") or "").strip()
    if not bruto:
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON não configurada")
    try:
        credencial = service_account.Credentials.from_service_account_info(json.loads(bruto), scopes=[ESCOPO])
    except Exception:
        # "from None" e sem o erro original: ele pode trazer trecho da chave.
        raise RuntimeError("GOOGLE_SERVICE_ACCOUNT_JSON não é a credencial de uma conta de serviço") from None
    return ConfiguracaoPlanilhas(
        credencial=credencial,
        planilhas={
            (ambiente.get(variavel) or "").strip() or padrao: abas for variavel, (padrao, abas) in PLANILHAS.items()
        },
    )


def baixar(
    config: ConfiguracaoPlanilhas, cliente: httpx.Client | None = None
) -> tuple[dict[str, Tabela], dict[str, str]]:
    """Lê todas as abas. Devolve as tabelas lidas e, para as outras, o motivo da falha.

    O motivo nunca traz conteúdo da planilha, ID nem credencial: vai para o log.
    """
    tabelas: dict[str, Tabela] = {}
    try:
        token = _token(config)
    except GoogleAuthError as erro:
        motivo = f"sem acesso ao Google: {type(erro).__name__}"
        return tabelas, {nome: motivo for abas in config.planilhas.values() for nome in abas}

    falhas: dict[str, str] = {}
    fora_do_ar: str | None = None
    with cliente or httpx.Client(timeout=TIMEOUT_SEGUNDOS) as http:
        for planilha, abas in config.planilhas.items():
            motivo = fora_do_ar
            if motivo is None:
                try:
                    tabelas.update(_ler_abas(http, token, planilha, abas))
                    continue
                except httpx.HTTPStatusError as erro:
                    motivo = f"HTTP {erro.response.status_code}"
                except httpx.HTTPError as erro:
                    # Rede: as outras planilhas falhariam igual, e cada
                    # tentativa é mais um timeout com o lead esperando.
                    motivo = fora_do_ar = type(erro).__name__
                except (ValueError, KeyError, TypeError, AttributeError):
                    motivo = "resposta inesperada do Google"
            falhas.update(dict.fromkeys(abas, motivo))
    return tabelas, falhas


def _token(config: ConfiguracaoPlanilhas) -> str:
    pedido = google.auth.transport.requests.Request()
    config.credencial.refresh(partial(pedido, timeout=TIMEOUT_SEGUNDOS))
    return config.credencial.token


def _ler_abas(http: httpx.Client, token: str, planilha: str, abas: dict[str, str]) -> dict[str, Tabela]:
    resposta = http.get(
        f"{URL_API}/{planilha}/values:batchGet",
        params=[("ranges", f"'{aba}'") for aba in abas.values()],
        headers={"Authorization": f"Bearer {token}"},
    )
    resposta.raise_for_status()
    # O Google devolve na ordem pedida; aba vazia vem sem "values".
    faixas = resposta.json()["valueRanges"]
    if len(faixas) != len(abas):
        raise ValueError("faltou aba na resposta")
    return {nome: faixa.get("values", []) for nome, faixa in zip(abas, faixas)}
