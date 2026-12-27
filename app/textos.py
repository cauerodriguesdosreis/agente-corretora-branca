"""Transforma as falas da decisão (app/decisao.py) nos balões que o lead recebe.

Os textos estão em app/prompts/textos.md, para a corretora revisar sem passar
por Python. Dia, hora, endereço, região e documento vêm dos dados, nunca da IA.
"""

import re
from collections.abc import Sequence
from datetime import datetime

from app import decisao, roteiro
from app.dados import Agenda, consultar_documentos, consultar_regioes
from app.decisao import Fala
from app.legibilidade import _e_emoji
from app.prompts import textos

# Perguntas que ganham "Perfeito!" quando vêm sozinhas: aí respondem a algo que o lead contou.
COM_ACOLHIDA = frozenset(
    {"pergunta_contato", "pergunta_vinculo", "pergunta_caminho", "pergunta_periodo", "pergunta_horario", "pergunta_plantao"}
)
_TIPO_DE_RENDA = {"clt": "CLT", "autonomo": "Autonomo", "informal": "Autonomo"}


def montar(
    falas: Sequence[Fala],
    agenda: Agenda,
    *,
    nome: str | None = None,
    momento: datetime | None = None,
    depois_da_boas_vindas: bool = False,
    escrito: Sequence[str] = (),
) -> list[str]:
    """Os balões, na ordem. escrito: os da IA, no lugar da fala REDACAO."""
    baloes: list[str] = []
    for fala in falas:
        if fala.chave == decisao.ABERTURA:
            baloes += roteiro.abertura(nome, momento, depois_da_boas_vindas)
        elif fala.chave == decisao.REDACAO:
            baloes += escrito
        else:
            baloes += _fixa(fala, agenda, sozinha=len(falas) == 1)
    return baloes if any(f.chave == decisao.ABERTURA for f in falas) else _um_emoji_so(baloes)


def _fixa(fala: Fala, agenda: Agenda, sozinha: bool) -> list[str]:
    dados = dict(fala.dados)
    match fala.chave:
        case decisao.EXPLICACAO:
            return roteiro.explicacao() if dados["com_pergunta"] else roteiro.explicacao()[:-1]
        case "pergunta_renda" if not fala.de_novo:
            return roteiro.explicacao()[-1:]
        case decisao.LISTA:
            return ["\n".join([textos()["abertura_da_lista"][0], *_documentos(dados)])]
        case decisao.REGIAO:
            return _regiao(dados["lugar"])
    chave = fala.chave
    if "plantoes" in dados:
        plantoes = dados["plantoes"]
        if chave == "pergunta_outros_plantoes" and len(plantoes) == 1:
            chave = "pergunta_um_plantao"
        dados["plantoes"] = "\n".join(f"{p}: {agenda.endereco(p)}" for p in plantoes)
    baloes = [b.format(**dados) for b in textos()[f"{chave}_de_novo" if fala.de_novo else chave]]
    if sozinha and not fala.de_novo and chave in COM_ACOLHIDA:
        baloes[0] = f"{textos()['acolhida'][0]} {baloes[0][0].upper()}{baloes[0][1:]}"
    return [b[0].upper() + b[1:] for b in baloes]


def _documentos(ficha: dict) -> list[str]:
    outra = _TIPO_DE_RENDA.get(ficha["vinculo_outra_pessoa"] or "")
    lista = consultar_documentos(_TIPO_DE_RENDA.get(ficha["vinculo"], "Autonomo"), ficha["composicao_renda"], outra)
    return lista["lista"].splitlines()


def _regiao(lugar: str) -> list[str]:
    # Sem lugar ("ainda tem apartamento?"), é o lançamento do anúncio.
    achado = consultar_regioes(lugar or roteiro.lancamento())
    linhas = achado["regioes"] if achado["encontrou"] else achado["regioes_com_lancamento"]
    nomes = _enumerar([linha["regiao"] for linha in linhas])
    if not achado["encontrou"]:
        return [textos()["regiao_sem_lancamento"][0].format(regioes=nomes)]
    if len(linhas) > 1:
        return [textos()["regioes_encontradas"][0].format(regioes=nomes)]
    return [
        textos()["regiao_encontrada"][0].format(
            regiao=nomes, dormitorios=linhas[0]["dormitorios_disponiveis"]
        )
    ]


def _enumerar(nomes: Sequence[str]) -> str:
    return " e ".join([", ".join(nomes[:-1]), nomes[-1]]) if len(nomes) > 1 else nomes[0]


def _um_emoji_so(baloes: Sequence[str]) -> list[str]:
    """Só o primeiro emoji da resposta fica: cada texto fixo pode ter o seu, e juntos sobram."""
    ja_teve = False
    novos = []
    for balao in baloes:
        letras = []
        for letra in balao:
            if _e_emoji(letra):
                if ja_teve:
                    continue
                ja_teve = True
            letras.append(letra)
        novos.append(re.sub(r" {2,}", " ", "".join(letras)).strip())
    return novos
