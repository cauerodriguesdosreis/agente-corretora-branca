"""Tira o CPF do texto antes de gravar e antes de mandar para a IA (LGPD).

O agente nunca precisa do CPF: quem faz a análise de crédito é a corretora,
que o lê no WhatsApp. Aqui ele vira CPF_REMOVIDO em dois pontos: na leitura
do evento (app/eventos.py), antes do banco, e na montagem da conversa para a
IA (app/agent.py), que cobre as mensagens gravadas antes desta regra.
"""

import re

CPF_REMOVIDO = "[CPF removido]"

# Com pontuação (000.000.000-00 ou 000000000-00) o formato já diz que é CPF,
# e sai mesmo com dígito errado: quem errou um número ainda mandou o CPF.
# Só algarismos, pode ser telefone com DDD: aí quem decide são os dígitos
# verificadores. O hífen pode vir trocado pelo teclado do celular.
_CPF = re.compile(
    r"(?<!\d)(?:(?:\d{3}\.\d{3}\.\d{3}|\d{9})[-\u2010\u2011\u2013]\d{2}|(?P<so_digitos>\d{11}))(?!\d)"
)


def remover_cpf(texto: str) -> str:
    """Troca cada CPF do texto por CPF_REMOVIDO; o resto fica igual."""
    return _CPF.sub(_trocar, texto)


def _trocar(achado: re.Match[str]) -> str:
    digitos = achado["so_digitos"]
    if digitos and not _verificadores_batem(digitos):
        return achado[0]
    return CPF_REMOVIDO


def _verificadores_batem(digitos: str) -> bool:
    numeros = [int(d) for d in digitos]
    for posicao in (9, 10):
        soma = sum(n * peso for n, peso in zip(numeros[:posicao], range(posicao + 1, 1, -1)))
        if soma * 10 % 11 % 10 != numeros[posicao]:
            return False
    return True
