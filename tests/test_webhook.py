"""Automated version of scripts/simular_ycloud.py.

Checks the YCloud signature (HMAC-SHA256 over "<timestamp>.<raw body>")
without starting the server by hand.
"""

import hashlib
import hmac
import time

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.webhook import TOLERANCIA_SEGUNDOS, assinatura_valida

SEGREDO = "segredo-de-teste"
CORPO = b'{"teste": true}'


def assinar(corpo: bytes, segredo: str = SEGREDO, t: int | None = None) -> str:
    t_texto = str(int(time.time()) if t is None else t)
    s = hmac.new(segredo.encode(), t_texto.encode() + b"." + corpo, hashlib.sha256).hexdigest()
    return f"t={t_texto},s={s}"


# --- assinatura_valida -------------------------------------------------------


def test_assinatura_correta_e_aceita():
    assert assinatura_valida(assinar(CORPO), CORPO, SEGREDO) is True


def test_segredo_errado_e_recusado():
    assert assinatura_valida(assinar(CORPO, segredo="outro"), CORPO, SEGREDO) is False


def test_corpo_alterado_e_recusado():
    assert assinatura_valida(assinar(CORPO), b'{"teste": false}', SEGREDO) is False


def test_evento_antigo_e_recusado():
    antigo = int(time.time()) - TOLERANCIA_SEGUNDOS - 1
    assert assinatura_valida(assinar(CORPO, t=antigo), CORPO, SEGREDO) is False


@pytest.mark.parametrize("cabecalho", [None, "", "abc", "t=123", "s=abc", "t=agora,s=abc"])
def test_cabecalho_ausente_ou_malformado_e_recusado(cabecalho):
    assert assinatura_valida(cabecalho, CORPO, SEGREDO) is False


# --- rota POST /webhook/ycloud -------------------------------------------------


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", SEGREDO)
    return TestClient(app)


def test_rota_aceita_evento_assinado(cliente):
    resposta = cliente.post(
        "/webhook/ycloud",
        content=CORPO,
        headers={"Content-Type": "application/json", "YCloud-Signature": assinar(CORPO)},
    )
    assert resposta.status_code == 200


def test_rota_recusa_evento_sem_assinatura(cliente):
    resposta = cliente.post("/webhook/ycloud", content=CORPO)
    assert resposta.status_code == 401

def test_servidor_nao_sobe_sem_segredo(monkeypatch):
    monkeypatch.delenv("YCLOUD_WEBHOOK_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="YCLOUD_WEBHOOK_SECRET"):
        with TestClient(app):
            pass


def test_servidor_nao_sobe_sem_banco(monkeypatch):
    monkeypatch.setenv("YCLOUD_WEBHOOK_SECRET", SEGREDO)
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        with TestClient(app):
            pass


def test_rota_recusa_corpo_que_nao_e_json(cliente):
    corpo = b"nao e json"
    resposta = cliente.post("/webhook/ycloud", content=corpo, headers={"YCloud-Signature": assinar(corpo)})
    assert resposta.status_code == 400
