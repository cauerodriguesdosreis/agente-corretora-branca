"""IA de mentira para os testes: devolve chamadas de ferramenta prontas, uma por nome de ferramenta."""

import json
from types import SimpleNamespace


def chamada(nome, argumentos):
    texto = argumentos if isinstance(argumentos, str) else json.dumps(argumentos)
    funcao = SimpleNamespace(name=nome, arguments=texto)
    return SimpleNamespace(content=None, tool_calls=[SimpleNamespace(id="1", type="function", function=funcao)])


def sinal(nome, trecho, valor="", modo="afirma", de_quem="lead"):
    return {"trecho": trecho, "sinal": nome, "de_quem": de_quem, "modo": modo, "valor": valor}


class IAFalsa:
    """respostas: nome da ferramenta -> lista do que ela devolve, em ordem; a última se repete.

    Cada item são os argumentos da chamada, uma exceção para levantar ou None
    (a IA respondeu sem chamar a ferramenta).
    """

    PADRAO = {
        "registrar_sinais": [{"sinais": [sinal("nao_entendido", "")]}],
        "responder": [{"texto": "Tá joia, sem pressa 😊", "sem_dado": False}],
        "revisar": [{"problema": "nenhum"}],
    }

    def __init__(self, ao_responder=None, **respostas):
        self.respostas = {nome: list(respostas.get(nome, padrao)) for nome, padrao in self.PADRAO.items()}
        self.ao_responder = ao_responder
        self.pedidos = []

    @property
    def nomes(self):
        return [nome for nome, _ in self.pedidos]

    def ler(self, *sinais):
        """Troca o que a próxima leitura devolve."""
        self.respostas["registrar_sinais"] = [{"sinais": list(sinais)}]
        return self

    def chamar(self, mensagens, ferramentas=None, escolha_ferramenta=None, **opcoes):
        nome = ferramentas[0]["function"]["name"]
        assert escolha_ferramenta == "required"
        self.pedidos.append((nome, mensagens[-1]["content"]))
        if self.ao_responder:
            self.ao_responder()
        fila = self.respostas[nome]
        item = fila.pop(0) if len(fila) > 1 else fila[0]
        if isinstance(item, BaseException):
            raise item
        return SimpleNamespace(content="texto solto", tool_calls=None) if item is None else chamada(nome, item)
