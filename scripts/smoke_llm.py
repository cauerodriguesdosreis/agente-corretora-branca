"""Confere o provedor da IA: chave, URL, modelo e tool calling, numa chamada só.

Uso:
    LLM_BASE_URL=https://... LLM_API_KEY=... LLM_MODEL=... python scripts/smoke_llm.py

Usa o mesmo cliente do agente (app/llm.py), com uma ferramenta de teste
(consultar_horario) e tool_choice "required", para o modelo ser obrigado a
chamá-la. Não toca no banco nem no WhatsApp: só uma requisição ao provedor.

Saída 0 quando veio tool_call; 1 quando não veio ou deu erro. A chave nunca
é impressa.
"""

import json
import sys
from pathlib import Path

# Rodando como "python scripts/smoke_llm.py", a raiz do repo não está no path.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import openai  # noqa: E402

from app import llm  # noqa: E402

FERRAMENTA = {
    "type": "function",
    "function": {
        "name": "consultar_horario",
        "description": "Devolve o horário de atendimento da corretora.",
        "parameters": {
            "type": "object",
            "properties": {
                "dia": {"type": "string", "description": "Dia da semana, ex.: sábado"},
            },
            "required": ["dia"],
        },
    },
}

MENSAGENS = [
    {
        "role": "system",
        "content": "Você é um assistente de teste. Para responder sobre horário, use sempre a ferramenta consultar_horario.",
    },
    {"role": "user", "content": "Qual o horário de atendimento no sábado?"},
]


def main() -> int:
    try:
        config = llm.ler_configuracao()
    except RuntimeError as erro:
        print(f"Configuração inválida: {erro}")
        return 1

    print(f"Provedor: {config.base_url}  modelo: {config.model}")
    cliente = llm.ClienteChat(config)
    try:
        mensagem = cliente.chamar(MENSAGENS, [FERRAMENTA], "required")
    except llm.LimiteDoProvedor as erro:
        print(f"FALHOU: limite do provedor motivo={erro.motivo} status={erro.status}")
        return 1
    except openai.APIStatusError as erro:
        # Corpo do erro ajuda a achar parâmetro não suportado pelo provedor;
        # não traz a chave.
        print(f"FALHOU: {type(erro).__name__} status={erro.status_code} corpo={erro.body}")
        return 1
    except openai.APIError as erro:
        print(f"FALHOU: {type(erro).__name__}: {erro}")
        return 1

    chamadas = mensagem.tool_calls or []
    if not chamadas:
        print("SEM tool_call: o modelo respondeu em texto. Tool calling não está funcionando com este provedor/modelo.")
        return 1
    for chamada in chamadas:
        try:
            argumentos = json.loads(chamada.function.arguments or "{}")
        except ValueError:
            argumentos = chamada.function.arguments
        print(f"OK: veio tool_call {chamada.function.name} argumentos={argumentos}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
