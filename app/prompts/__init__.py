"""Textos do agente que a Corretora Branca revisa sem passar por Python.

- sistema.md: prompt de sistema da IA.
- pontes.md: mensagens-ponte da passagem para a corretora (ADR 0005), uma
  por motivo. Texto fixo, nunca da IA.

Os dois são lidos e validados uma vez, na subida (app/main.py): arquivo
ausente, vazio ou inválido derruba o servidor, em vez de o agente responder
sem regras ou passar uma conversa em silêncio.
"""

import re
import string
from functools import cache
from pathlib import Path

from app.guardrails import HandoffReason, check_outbound

# Boas-vindas de fora do horário (app/atendimento.py). Fica aqui, e não no
# atendimento, porque o repositório também precisa dela: não é resposta de
# verdade, então não tira a conversa da lista de sem resposta (ADR 0007).
BOAS_VINDAS = (
    "Oie! Aqui é o Cauê, assistente virtual da Corretora Branca 😊 Recebi sua mensagem! "
    "Nosso atendimento é das 6h às 21h. Amanhã cedinho a gente continua, tá bom?"
)

ARQUIVO_SISTEMA = Path(__file__).with_name("sistema.md")
ARQUIVO_PONTES = Path(__file__).with_name("pontes.md")

MAX_BALOES_PONTE = 3
# Só a ponte da visita e a do sem_horario levam o que o lead disse; nas
# outras, uma chave seria erro de digitação que chegaria ao lead como "{dia}".
CAMPOS_DA_VISITA = frozenset({"dia", "horario", "local"})
CAMPOS_POR_MOTIVO = {
    HandoffReason.VISIT_CHOSEN.value: CAMPOS_DA_VISITA,
    HandoffReason.NO_TIME_FITS.value: frozenset({"preferencia"}),
}
# Valores de exemplo para conferir essas pontes contra as travas.
_EXEMPLOS = {"dia": "segunda-feira, 15/12", "horario": "11h", "local": "Interlagos", "preferencia": "sábado de manhã"}

_CABECALHO = re.compile(r"^# (.*)$", re.MULTILINE)
_LINHA_EM_BRANCO = re.compile(r"\n\s*\n")


@cache
def prompt_do_sistema() -> str:
    """Lê o prompt uma vez e guarda em memória."""
    texto = ARQUIVO_SISTEMA.read_text(encoding="utf-8").strip()
    if not texto:
        raise RuntimeError(f"{ARQUIVO_SISTEMA.name} está vazio")
    return texto


@cache
def pontes() -> dict[str, list[str]]:
    """Pontes de pontes.md por motivo (valor de HandoffReason), já em balões."""
    return ler_pontes(ARQUIVO_PONTES.read_text(encoding="utf-8"))


def ponte(motivo: HandoffReason, detalhe: dict[str, str] | None = None) -> list[str]:
    """Balões da ponte do motivo; na visita, com dia, horário e local, e no
    sem_horario, com a preferência do lead."""
    baloes = pontes()[motivo.value]
    if motivo.value not in CAMPOS_POR_MOTIVO:
        return list(baloes)
    return [balao.format(**(detalhe or {})) for balao in baloes]


def ler_pontes(texto: str) -> dict[str, list[str]]:
    """Separa os blocos "# motivo" e confere cada um. O que vem antes do primeiro é explicação."""
    partes = _CABECALHO.split(texto)
    validos = {m.value for m in HandoffReason}
    blocos: dict[str, list[str]] = {}
    for i in range(1, len(partes), 2):
        motivo, corpo = partes[i].strip(), partes[i + 1]
        if motivo not in validos:
            raise RuntimeError(f"{ARQUIVO_PONTES.name}: motivo desconhecido: {motivo}")
        if motivo in blocos:
            raise RuntimeError(f"{ARQUIVO_PONTES.name}: motivo repetido: {motivo}")
        blocos[motivo] = _validar_bloco(motivo, corpo)
    faltando = sorted(validos - set(blocos))
    if faltando:
        raise RuntimeError(f"{ARQUIVO_PONTES.name}: falta ponte para: {', '.join(faltando)}")
    return blocos


def _validar_bloco(motivo: str, corpo: str) -> list[str]:
    baloes = [b.strip() for b in _LINHA_EM_BRANCO.split(corpo) if b.strip()]
    if not baloes:
        raise RuntimeError(f"{ARQUIVO_PONTES.name}: ponte vazia: {motivo}")
    if len(baloes) > MAX_BALOES_PONTE:
        raise RuntimeError(f"{ARQUIVO_PONTES.name}: mais de {MAX_BALOES_PONTE} balões: {motivo}")
    esperados = CAMPOS_POR_MOTIVO.get(motivo, frozenset())
    try:
        campos = {nome for b in baloes for _, nome, _, _ in string.Formatter().parse(b) if nome is not None}
    except ValueError:
        raise RuntimeError(f"{ARQUIVO_PONTES.name}: chave sem par em: {motivo}") from None
    if campos != esperados:
        raise RuntimeError(
            f"{ARQUIVO_PONTES.name}: {motivo} usa {sorted(campos)}, esperado {sorted(esperados)}"
        )
    preenchidos = [b.format(**_EXEMPLOS) for b in baloes] if esperados else baloes
    for balao in preenchidos:
        verificacao = check_outbound(balao)
        if not verificacao.allowed:
            raise RuntimeError(f"{ARQUIVO_PONTES.name}: {motivo} quebra a trava {verificacao.rule}")
    return baloes
