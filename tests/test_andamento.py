from datetime import date

from app.andamento import Andamento, de_json, para_json


def test_campo_de_outra_versao_e_ignorado_e_campo_ausente_fica_no_padrao():
    dados = {**para_json(Andamento(etapa="v_horario", dia=date(2027, 1, 4))), "campo_antigo": 1}
    del dados["audios"]

    assert de_json(dados) == Andamento(etapa="v_horario", dia=date(2027, 1, 4))
