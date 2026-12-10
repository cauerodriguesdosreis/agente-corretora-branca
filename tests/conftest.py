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
