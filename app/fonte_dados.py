"""De onde vêm regiões, documentos, agenda e endereços que as ferramentas consultam (ADR 0008).

Com PLANILHAS_ATIVAS true, das planilhas da corretora no Google Sheets, com
cache em memória; senão, dos CSVs de app/dados/, que também são a reserva.
As duas fontes passam pela mesma validação.

Falha nunca chega ao lead: conjunto que não deu para ler ou veio inválido
fica na última versão boa (no começo, a dos CSVs). No log vai o motivo, sem
o conteúdo das células.
"""

import csv
import re
import threading
import time
from functools import cache
from pathlib import Path

from app import planilhas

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
        "referencia_publica",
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
    "enderecos_plantao.csv": ("local", "endereco"),
}

TIPOS_RENDA = ("CLT", "Autonomo")
# Linhas de documentos.csv que entram no fim da lista quando o lead junta
# renda. Não é um tipo de renda: a IA não pode pedir só elas.
LINHAS_DA_COMPOSICAO = "Composicao"
DIAS_SEMANA = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
# Comparadas como estão escritas: as ferramentas procuram pelo valor exato, e
# "Terca" faria a terça sumir da agenda sem ninguém ver.
LISTAS_FECHADAS = {
    "documentos.csv": ("tipo_renda", (*TIPOS_RENDA, LINHAS_DA_COMPOSICAO)),
    "agenda_plantao.csv": ("dia_semana", DIAS_SEMANA),
}

# A mudança da corretora aparece em até 10 minutos, sem uma ida ao Google a
# cada resposta.
VALIDADE_SEGUNDOS = 10 * 60
# Depois de uma falha, tenta de novo antes disso; mas não a cada resposta,
# porque com o Google fora do ar cada tentativa é um timeout.
NOVA_TENTATIVA_SEGUNDOS = 60

Dados = dict[str, list[dict[str, str]]]


class DadosInvalidos(RuntimeError):
    """Conjunto que não passou na validação. A mensagem não traz o conteúdo das células."""


_trava = threading.Lock()
_cache: Dados | None = None
_vale_ate = 0.0


def carregar_dados() -> Dados:
    """Os 4 conjuntos, já validados. Quem precisa de mais de um usa a mesma
    chamada: entre duas, a planilha pode ter mudado."""
    global _cache, _vale_ate
    if not planilhas.ativas():
        return carregar_csvs()
    # A trava faz uma leitura só quando vários leads escrevem juntos. Quem
    # chama está numa thread (to_thread), então o servidor não para.
    with _trava:
        if _cache is None or _agora() >= _vale_ate:
            _cache, completo = _atualizar(_cache or carregar_csvs())
            _vale_ate = _agora() + (VALIDADE_SEGUNDOS if completo else NOVA_TENTATIVA_SEGUNDOS)
        return _cache


@cache
def carregar_csvs() -> Dados:
    """Lê e valida os CSVs uma vez.

    O main.py chama na subida: arquivo ausente, vazio, sem coluna ou plantão
    sem endereço derruba o servidor, em vez de o agente responder "vou
    confirmar" para tudo.
    """
    dados = {nome: _ler_csv(nome) for nome in COLUNAS}
    sem_endereco = plantoes_sem_endereco(dados)
    if sem_endereco:
        raise DadosInvalidos(f"enderecos_plantao.csv sem endereço de: {', '.join(sem_endereco)}")
    return dados


def limpar_cache() -> None:
    """Para os testes: a próxima consulta lê tudo de novo."""
    global _cache, _vale_ate
    _cache, _vale_ate = None, 0.0
    carregar_csvs.cache_clear()


def validar(nome: str, tabela: planilhas.Tabela) -> list[dict[str, str]]:
    """Cabeçalho e linhas viram dicionários só com as COLUNAS; coluna a mais é ignorada."""
    cabecalho = [str(c).strip() for c in tabela[0]] if tabela else []
    faltando = [c for c in COLUNAS[nome] if c not in cabecalho]
    if faltando:
        raise DadosInvalidos(f"{nome} sem a(s) coluna(s): {', '.join(faltando)}")
    posicoes = {c: cabecalho.index(c) for c in COLUNAS[nome]}
    coluna_fechada, opcoes = LISTAS_FECHADAS.get(nome, (None, ()))
    linhas = []
    for numero, celulas in enumerate(tabela[1:], start=2):
        # O Google corta as células vazias do fim da linha.
        linha = {c: str(celulas[i]).strip() if i < len(celulas) else "" for c, i in posicoes.items()}
        if not any(linha.values()):
            continue
        if coluna_fechada and linha[coluna_fechada] not in opcoes:
            raise DadosInvalidos(f"{nome} linha {numero}: {coluna_fechada} fora da lista ({', '.join(opcoes)})")
        linhas.append(linha)
    if not linhas:
        raise DadosInvalidos(f"{nome} está vazio")
    return linhas


def plantoes_sem_endereco(dados: Dados) -> list[str]:
    com_endereco = {linha["local"] for linha in dados["enderecos_plantao.csv"] if linha["endereco"]}
    da_agenda = {local for linha in dados["agenda_plantao.csv"] for local in separar_locais(linha["local_plantao"])}
    return sorted(da_agenda - com_endereco)


def separar_locais(texto: str) -> list[str]:
    """ "Guarapiranga, Guido Caloi e Interlagos" -> ["Guarapiranga", "Guido Caloi", "Interlagos"]."""
    return [p.strip() for p in re.split(r",|\s+e\s+", texto) if p.strip()]


def _ler_csv(nome: str) -> list[dict[str, str]]:
    with (PASTA_DADOS / nome).open(encoding="utf-8", newline="") as arquivo:
        return validar(nome, list(csv.reader(arquivo)))


def _atualizar(boa: Dados) -> tuple[Dados, bool]:
    """Troca em `boa` cada conjunto que veio certo do Google; False se algum ficou para trás."""
    try:
        tabelas, falhas = planilhas.baixar(planilhas.ler_credencial())
        novos: Dados = {}
        for nome, tabela in tabelas.items():
            try:
                novos[nome] = validar(nome, tabela)
            except DadosInvalidos as erro:
                falhas[nome] = str(erro)
        # Agenda e endereços valem juntos: se não combinam, voltam os dois
        # para o último par bom, e nunca se oferece plantão sem endereço.
        if plantoes_sem_endereco({**boa, **novos}):
            for nome in ("agenda_plantao.csv", "enderecos_plantao.csv"):
                novos.pop(nome, None)
                falhas.setdefault(nome, "plantão da agenda sem endereço")
    except Exception as erro:
        # Nada daqui pode calar o agente. Só o tipo: a mensagem pode trazer conteúdo.
        print(f"Planilhas: leitura falhou ({type(erro).__name__}), vale a última versão boa")
        return boa, False
    for nome, motivo in falhas.items():
        print(f"Planilhas: {nome} não atualizado ({motivo}), vale a última versão boa")
    print(f"Planilhas: {len(novos)} de {len(COLUNAS)} conjuntos lidos do Google")
    return {**boa, **novos}, not falhas


def _agora() -> float:
    return time.monotonic()
