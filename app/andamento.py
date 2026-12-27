"""Em que ponto a conversa está: etapa, o que foi oferecido, escolhido e contado.

Uma linha por lead na tabela andamentos. O código grava o que ele mesmo
perguntou e ofereceu, em vez de reler o texto das mensagens para descobrir.

O andamento novo é gravado junto com a resposta (respostas.andamento) e só
passa a valer quando o primeiro balão dela sai: resposta que nunca saiu não
muda a etapa nem conta uma pergunta de valor (app/repositorio.py, ADR 0009).
"""

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date
from typing import Any

INICIO = "inicio"
ABERTURA = "abertura"
CONTATO = "contato"
RENDA = "renda"
VINCULO = "vinculo"
CAMINHO = "caminho"
DOCUMENTOS = "documentos"
V_PERIODO = "v_periodo"
V_HORARIO = "v_horario"
V_PLANTAO = "v_plantao"
V_PREFERENCIA = "v_preferencia"
ENCERRADA = "encerrada"
# As mesmas do CHECK em db/schema.sql.
ETAPAS = (
    INICIO, ABERTURA, CONTATO, RENDA, VINCULO, CAMINHO, DOCUMENTOS,
    V_PERIODO, V_HORARIO, V_PLANTAO, V_PREFERENCIA, ENCERRADA,
)  # fmt: skip


@dataclass(frozen=True)
class Andamento:
    """Os campos são as colunas de andamentos, com o mesmo nome."""

    etapa: str = INICIO
    # Para onde voltar quando quem se despediu escreve de novo.
    etapa_anterior: str | None = None
    explicacao_enviada: bool = False
    # 'analise' ou 'visita': o caminho que o lead escolheu.
    quer: str | None = None
    periodo: str | None = None
    # O dia da oferta em vigor; dia_pedido: foi o lead quem disse.
    dia: date | None = None
    dia_pedido: bool = False
    horarios_oferecidos: tuple[str, ...] = ()
    horario: str | None = None
    plantoes_oferecidos: tuple[str, ...] = ()
    plantao: str | None = None
    plantoes_recusados: tuple[str, ...] = ()
    # Hora ou lugar fora da oferta, nas palavras do lead, para a passagem.
    preferencia: str | None = None
    recusou_analise: bool = False
    recusou_visita: bool = False
    # A última fala do agente foi um convite: "pode ser" é um pedido de visita.
    convidou_visita: bool = False
    # Uma por turno respondido, não por mensagem.
    perguntas_valor: int = 0
    audios: int = 0
    # Turnos seguidos sem avanço, qualquer que seja o sinal; avançou, zera.
    sem_avanco: int = 0
    # Vezes em que o lead adiou ou foi consultar alguém.
    adiamentos: int = 0
    desistencias: int = 0
    # Sinais de pergunta feitos antes da abertura, para responder depois dela.
    perguntas_abertas: tuple[str, ...] = ()
    # Perguntas sem resposta nos dados, para o alerta da corretora.
    duvidas: tuple[str, ...] = ()


CAMPOS = tuple(campo.name for campo in fields(Andamento))


def para_json(andamento: Andamento) -> dict[str, Any]:
    dados = asdict(andamento)
    dados["dia"] = andamento.dia.isoformat() if andamento.dia else None
    return dados


def de_json(dados: Mapping[str, Any]) -> Andamento:
    """Campo desconhecido é ignorado: a resposta pode ter sido gravada por outra versão do código."""
    valores = {nome: tuple(v) if isinstance(v, list) else v for nome, v in dados.items() if nome in CAMPOS}
    if isinstance(valores.get("dia"), str):
        valores["dia"] = date.fromisoformat(valores["dia"])
    return Andamento(**valores)
