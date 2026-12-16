import json
from pathlib import Path

import pytest

EXEMPLOS = Path(__file__).parent / "exemplos_ycloud"


@pytest.fixture
def exemplo():
    """Carrega um evento de tests/exemplos_ycloud/.

    Os arquivos são os exemplos da documentação da YCloud copiados como estão,
    para os testes acompanharem o formato real dos webhooks.
    """

    def carregar(nome: str) -> dict:
        return json.loads((EXEMPLOS / f"{nome}.json").read_text(encoding="utf-8"))

    return carregar


@pytest.fixture
def evento(exemplo):
    """Exemplo da YCloud com o número do lead trocado por um número no formato real.

    Os exemplos da documentação usam "CUSTOMER-PHONE-NUMBER", que não é E.164 e
    não serve para testar NUMEROS_LIBERADOS. Os números dos testes são fictícios.
    """

    def montar(nome: str, telefone: str, texto: str | None = None) -> dict:
        ev = exemplo(nome)
        if "whatsappInboundMessage" in ev:
            dados, campo = ev["whatsappInboundMessage"], "from"  # o lead escreveu
        else:
            dados, campo = ev["whatsappMessage"], "to"  # eco: o lead é o destinatário
        dados[campo] = telefone
        if texto is not None:
            dados["text"] = {"body": texto}
        return ev

    return montar


def pytest_terminal_summary(terminalreporter):
    """Tabela dos evals com a IA de verdade: só aparece quando eles rodaram."""
    from tests.test_evals import RESULTS

    if not RESULTS:
        return
    escrever = terminalreporter.write_line
    terminalreporter.section("evals do agente")
    escrever("| cenário | passou | resposta | ferramentas | tokens (entrada/saída) |")
    escrever("|---|---|---|---|---|")
    for linha in RESULTS:
        resposta = linha.get("reply", "").replace("|", "\\|").replace("\n", " ⏎ ")
        escrever(
            f"| {linha['id']} | {'sim' if linha['passed'] else 'NÃO'} | {resposta} "
            f"| {linha.get('tools', '-')} | {linha.get('tokens', '-')} |"
        )
