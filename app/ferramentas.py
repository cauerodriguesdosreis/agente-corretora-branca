"""Ferramentas que a IA pode chamar: consultas às planilhas da corretora (app/dados/).

Funções puras, sem rede nem banco: leem os CSVs carregados na subida e
devolvem só o que pode chegar ao lead. A IA não inventa região, documento
nem horário; pergunta aqui.

executar(nome, argumentos_json) é a única porta de entrada usada pelo
agente: nunca levanta exceção. Nome desconhecido ou argumento inválido vira
{"erro": ...}, que volta para a IA como resultado da ferramenta, em vez de
derrubar o atendimento.
"""

import csv
import json
import unicodedata
from functools import cache
from pathlib import Path
from typing import Any

PASTA_DADOS = Path(__file__).with_name("dados")

COLUNAS = {
    "regioes.csv": (
        "regiao",
        "zona_sp",
        "dormitorios_disponiveis",
        "lancamento_ativo",
        "observacao_interna",
        "varanda",
        "vaga_de_garagem",
    ),
    "documentos.csv": ("tipo_renda", "documento", "obrigatorio", "observacao"),
    "agenda_plantao.csv": (
        "dia_semana",
        "horario_manha",
        "horario_tarde",
        "horario_noite",
        "local_plantao",
        "ativo",
    ),
}

TIPOS_RENDA = ("CLT", "Autonomo")
DIAS_SEMANA = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")

# "ambos" na planilha quer dizer que há unidades com e sem. Traduzido aqui
# para a IA não ler como "todas têm" (o prompt proíbe dizer isso).
_ALGUMAS_UNIDADES = "em algumas unidades"


def _normalizar(texto: str) -> str:
    """Minúsculas e sem acento: "Sábado", "sabado" e "SÁBADO" casam."""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode()
    return sem_acento.strip().lower()


def _ler_csv(nome: str) -> list[dict[str, str]]:
    caminho = PASTA_DADOS / nome
    with caminho.open(encoding="utf-8", newline="") as arquivo:
        leitor = csv.DictReader(arquivo)
        faltando = [c for c in COLUNAS[nome] if c not in (leitor.fieldnames or ())]
        if faltando:
            raise RuntimeError(f"{nome} sem a(s) coluna(s): {', '.join(faltando)}")
        linhas = [{c: (v or "").strip() for c, v in linha.items() if c} for linha in leitor]
    if not linhas:
        raise RuntimeError(f"{nome} está vazio")
    return linhas


@cache
def carregar_dados() -> dict[str, list[dict[str, str]]]:
    """Lê e valida os três CSVs uma vez.

    O main.py chama na subida: arquivo ausente, vazio ou sem coluna derruba
    o servidor, em vez de o agente responder "vou confirmar" para tudo.
    """
    return {nome: _ler_csv(nome) for nome in COLUNAS}


def _sim(valor: str) -> bool:
    return _normalizar(valor) == "sim"


def _texto_opcional(nome: str, valor: Any) -> str | None:
    if valor is None:
        return None
    if not isinstance(valor, str):
        raise ValueError(f"{nome} deve ser texto")
    return valor.strip() or None


def consultar_regioes(zona_sp: str | None = None) -> dict[str, Any]:
    """Regiões com lançamento ativo, opcionalmente só de uma zona de SP."""
    zona = _texto_opcional("zona_sp", zona_sp)
    regioes = []
    for linha in carregar_dados()["regioes.csv"]:
        if not _sim(linha["lancamento_ativo"]):
            continue
        if zona and _normalizar(linha["zona_sp"]) != _normalizar(zona):
            continue
        # Lista de campos permitidos, não de proibidos: observacao_interna é
        # anotação da corretora e nunca sai, nem se a planilha ganhar coluna.
        regioes.append(
            {
                "regiao": linha["regiao"],
                "zona_sp": linha["zona_sp"],
                "dormitorios_disponiveis": linha["dormitorios_disponiveis"],
                "varanda": _caracteristica(linha["varanda"]),
                "vaga_de_garagem": _caracteristica(linha["vaga_de_garagem"]),
            }
        )
    return {"regioes": regioes}


def _caracteristica(valor: str) -> str:
    return _ALGUMAS_UNIDADES if _normalizar(valor) == "ambos" else valor


def consultar_documentos(tipo_renda: str) -> dict[str, Any]:
    """Documentos para a análise de crédito, por tipo de renda."""
    bruto = _texto_opcional("tipo_renda", tipo_renda)
    tipo = next((t for t in TIPOS_RENDA if bruto and _normalizar(t) == _normalizar(bruto)), None)
    if tipo is None:
        raise ValueError(f"tipo_renda deve ser um de: {', '.join(TIPOS_RENDA)}")
    documentos = [
        {
            "documento": linha["documento"],
            "obrigatorio": _sim(linha["obrigatorio"]),
            "observacao": linha["observacao"] or None,
        }
        for linha in carregar_dados()["documentos.csv"]
        if linha["tipo_renda"] == tipo
    ]
    return {"tipo_renda": tipo, "documentos": documentos}


def consultar_horarios_plantao(dia_semana: str | None = None) -> dict[str, Any]:
    """Horários do plantão de vendas ativos, opcionalmente de um dia só."""
    bruto = _texto_opcional("dia_semana", dia_semana)
    dia = None
    if bruto:
        # "segunda-feira" e "segunda" valem o mesmo.
        chave = _normalizar(bruto).removesuffix("-feira").removesuffix(" feira")
        dia = next((d for d in DIAS_SEMANA if _normalizar(d) == chave), None)
        if dia is None:
            raise ValueError(f"dia_semana deve ser um de: {', '.join(DIAS_SEMANA)}")
    plantao = [
        {
            "dia_semana": linha["dia_semana"],
            "manha": linha["horario_manha"],
            "tarde": linha["horario_tarde"],
            "noite": linha["horario_noite"],
            "local_plantao": linha["local_plantao"],
        }
        for linha in carregar_dados()["agenda_plantao.csv"]
        if _sim(linha["ativo"]) and (dia is None or linha["dia_semana"] == dia)
    ]
    return {"plantao": plantao}


_FUNCOES = {
    "consultar_regioes": consultar_regioes,
    "consultar_documentos": consultar_documentos,
    "consultar_horarios_plantao": consultar_horarios_plantao,
}

NOMES = frozenset(_FUNCOES)

FERRAMENTAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "consultar_regioes",
            "description": (
                "Lista as regiões de São Paulo com lançamento ativo da Corretora Branca: zona, "
                "dormitórios disponíveis e se há varanda e vaga de garagem. Use antes de falar "
                "de qualquer região. 'em algumas unidades' quer dizer que nem todas têm."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "zona_sp": {
                        "type": "string",
                        "description": "Zona de São Paulo para filtrar, ex.: Zona Sul. Omita para listar todas.",
                    }
                },
                "required": [],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consultar_documentos",
            "description": (
                "Lista os documentos para a análise de crédito conforme o tipo de renda do "
                "cliente. Use antes de dizer quais documentos ele precisa."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tipo_renda": {
                        "type": "string",
                        "enum": list(TIPOS_RENDA),
                        "description": "CLT (carteira assinada) ou Autonomo.",
                    }
                },
                "required": ["tipo_renda"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "consultar_horarios_plantao",
            "description": (
                "Lista os horários e o local do plantão de vendas para visita, por dia da "
                "semana. Use antes de falar de horário de visita."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "dia_semana": {
                        "type": "string",
                        "enum": list(DIAS_SEMANA),
                        "description": "Dia da semana para filtrar. Omita para listar a semana toda.",
                    }
                },
                "required": [],
            },
        },
    },
]


def executar(nome: str, argumentos_json: str | None) -> str:
    """Roda a ferramenta pedida pela IA e devolve o resultado em JSON.

    Nunca levanta exceção: o erro volta para a IA, que pode tentar de novo
    ou dizer que vai confirmar com a corretora.
    """
    funcao = _FUNCOES.get(nome)
    if funcao is None:
        return _json({"erro": f"ferramenta desconhecida: {nome}"})
    try:
        # Há provedor que manda "" ou "null" quando a ferramenta não tem argumento.
        argumentos = json.loads(argumentos_json) if (argumentos_json or "").strip() else {}
    except ValueError:
        return _json({"erro": "argumentos não são um JSON válido"})
    if argumentos is None:
        argumentos = {}
    if not isinstance(argumentos, dict):
        return _json({"erro": "argumentos devem ser um objeto JSON"})
    try:
        return _json(funcao(**argumentos))
    except TypeError:
        return _json({"erro": f"argumentos inválidos para {nome}"})
    except ValueError as erro:
        return _json({"erro": str(erro)})


def _json(valor: dict[str, Any]) -> str:
    # ensure_ascii=False: acentos legíveis e menos tokens de entrada.
    return json.dumps(valor, ensure_ascii=False)
