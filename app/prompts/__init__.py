"""Textos do agente que a Corretora Branca revisa sem passar por Python.

- sistema.md: prompt de sistema da IA.
- leitura.md: prompt da leitura (app/leitura.py), que define cada sinal do lead.
- resposta.md: prompt da redação (app/redacao.py), o pouco que a IA escreve.
- revisao.md: prompt da revisão do que ela escreveu.
- fatos.md: o que ela pode afirmar além do roteiro e das planilhas.
- pontes.md: mensagens-ponte da passagem para a corretora (ADR 0005), uma
  por motivo. Texto fixo, nunca da IA.
- textos.md: perguntas, respostas e acolhidas fixas, uma por bloco (montadas em
  app/textos.py). Texto fixo, nunca da IA.
- roteiro.md: abertura e explicação do roteiro inicial da corretora, com o
  trecho do anúncio isolado. Texto fixo, nunca da IA (montado em app/roteiro.py).

Todos são lidos e validados uma vez, na subida (app/main.py): arquivo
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
ARQUIVO_LEITURA = Path(__file__).with_name("leitura.md")
ARQUIVO_RESPOSTA = Path(__file__).with_name("resposta.md")
ARQUIVO_REVISAO = Path(__file__).with_name("revisao.md")
ARQUIVO_FATOS = Path(__file__).with_name("fatos.md")
ARQUIVO_PONTES = Path(__file__).with_name("pontes.md")
ARQUIVO_TEXTOS = Path(__file__).with_name("textos.md")
ARQUIVO_ROTEIRO = Path(__file__).with_name("roteiro.md")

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


def _ler(arquivo: Path) -> str:
    texto = arquivo.read_text(encoding="utf-8").strip()
    if not texto:
        raise RuntimeError(f"{arquivo.name} está vazio")
    return texto


@cache
def prompt_da_leitura() -> str:
    return _ler(ARQUIVO_LEITURA)


@cache
def prompt_da_resposta() -> str:
    return _ler(ARQUIVO_RESPOSTA)


@cache
def prompt_da_revisao() -> str:
    return _ler(ARQUIVO_REVISAO)


@cache
def fatos() -> str:
    """O que a IA pode afirmar. Fato que quebra uma trava derruba a subida."""
    texto = _ler(ARQUIVO_FATOS)
    for linha in texto.splitlines():
        verificacao = check_outbound(linha)
        if not verificacao.allowed:
            raise RuntimeError(f"{ARQUIVO_FATOS.name} quebra a trava {verificacao.rule}")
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


# --- textos.md ----------------------------------------------------------------

# Chaves de cada bloco; os que não estão aqui não têm nenhuma.
CHAVES_DOS_TEXTOS = {
    "pergunta_horario": frozenset({"dia", "um", "outro"}),
    "pergunta_horario_de_novo": frozenset({"dia", "um", "outro"}),
    "pergunta_plantao": frozenset({"dia", "horario", "plantoes"}),
    "pergunta_plantao_de_novo": frozenset({"plantoes"}),
    "pergunta_outros_plantoes": frozenset({"plantoes"}),
    "pergunta_um_plantao": frozenset({"plantoes"}),
    "pergunta_endereco": frozenset({"plantoes"}),
    "regiao_encontrada": frozenset({"regiao", "dormitorios"}),
    "regioes_encontradas": frozenset({"regioes"}),
    "regiao_sem_lancamento": frozenset({"regioes"}),
}
NOMES_DOS_TEXTOS = frozenset(CHAVES_DOS_TEXTOS) | {
    "acolhida", "pergunta_contato", "pergunta_contato_de_novo", "pergunta_renda_de_novo", "pergunta_vinculo",
    "pergunta_vinculo_lista", "pergunta_vinculo_de_novo", "pergunta_caminho", "pergunta_caminho_valor",
    "pergunta_caminho_de_novo", "pergunta_so_analise", "pergunta_so_analise_de_novo", "abertura_da_lista",
    "documentos_dependem", "pergunta_documentos", "pergunta_documentos_de_novo", "aguarda_documentos",
    "pergunta_periodo", "pergunta_periodo_de_novo", "pergunta_preferencia", "pergunta_preferencia_de_novo",
    "pergunta_regiao_visita", "pergunta_regiao_visita_de_novo", "valor_1", "valor_2", "pergunta_robo",
    "convite_visita", "convite_visita_de_novo", "confirma_com_a_corretora", "pede_para_escrever", "despedida",
}  # fmt: skip
_EXEMPLOS_DOS_TEXTOS = {
    "dia": "segunda-feira, 15/12", "um": "9h", "outro": "11h", "horario": "9h", "plantoes": "Interlagos: Rua Tal, 100",
    "regiao": "Interlagos", "dormitorios": "1 e 2", "regioes": "Interlagos e Campo Limpo",
}  # fmt: skip


@cache
def textos() -> dict[str, list[str]]:
    """Blocos de textos.md por nome, já em balões."""
    return ler_textos(ARQUIVO_TEXTOS.read_text(encoding="utf-8"))


def ler_textos(texto: str) -> dict[str, list[str]]:
    """Separa os blocos "# nome" e confere nomes, chaves e travas, como as pontes."""
    arquivo = ARQUIVO_TEXTOS.name
    partes = _CABECALHO.split(texto)
    blocos: dict[str, list[str]] = {}
    for i in range(1, len(partes), 2):
        nome = partes[i].strip()
        if nome not in NOMES_DOS_TEXTOS or nome in blocos:
            raise RuntimeError(f"{arquivo}: bloco desconhecido ou repetido: {nome}")
        baloes = [b.strip() for b in _LINHA_EM_BRANCO.split(partes[i + 1]) if b.strip()]
        if not baloes:
            raise RuntimeError(f"{arquivo}: bloco vazio: {nome}")
        try:
            chaves = {c for b in baloes for _, c, _, _ in string.Formatter().parse(b) if c is not None}
        except ValueError:
            raise RuntimeError(f"{arquivo}: chave sem par em: {nome}") from None
        esperadas = CHAVES_DOS_TEXTOS.get(nome, frozenset())
        if chaves != esperadas:
            raise RuntimeError(f"{arquivo}: {nome} usa {sorted(chaves)}, esperado {sorted(esperadas)}")
        for balao in baloes:
            verificacao = check_outbound(balao.format(**_EXEMPLOS_DOS_TEXTOS))
            if not verificacao.allowed:
                raise RuntimeError(f"{arquivo}: {nome} quebra a trava {verificacao.rule}")
        blocos[nome] = baloes
    faltando = sorted(NOMES_DOS_TEXTOS - set(blocos))
    if faltando:
        raise RuntimeError(f"{arquivo}: falta o bloco: {', '.join(faltando)}")
    return blocos


# --- roteiro.md ---------------------------------------------------------------

# Chaves de cada bloco do roteiro. Chave a mais ou a menos é erro de digitação
# que chegaria ao lead como "{nome}".
CHAVES_DO_ROTEIRO = {
    "lancamento": frozenset(),
    "abertura": frozenset({"nome", "saudacao", "lancamento"}),
    "abertura_depois_da_boas_vindas": frozenset({"nome", "saudacao", "lancamento"}),
    "explicacao": frozenset({"anuncio"}),
    "anuncio": frozenset(),
}
MAX_BALOES_ROTEIRO = 6
MAX_LANCAMENTO = 60
BALAO_DO_ANUNCIO = "{anuncio}"
# Para conferir as travas com as chaves preenchidas.
_EXEMPLOS_DO_ROTEIRO = {"nome": "Ana", "saudacao": "boa tarde"}


@cache
def roteiro() -> dict[str, list[str]]:
    """Blocos de roteiro.md por nome, já em balões."""
    return ler_roteiro(ARQUIVO_ROTEIRO.read_text(encoding="utf-8"))


def ler_roteiro(texto: str) -> dict[str, list[str]]:
    """Separa os blocos "# nome" e confere cada um, como as pontes. Antes do primeiro, é explicação."""
    partes = _CABECALHO.split(texto)
    blocos: dict[str, list[str]] = {}
    for i in range(1, len(partes), 2):
        nome, corpo = partes[i].strip(), partes[i + 1]
        if nome not in CHAVES_DO_ROTEIRO:
            raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: bloco desconhecido: {nome}")
        if nome in blocos:
            raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: bloco repetido: {nome}")
        baloes = [b.strip() for b in _LINHA_EM_BRANCO.split(corpo) if b.strip()]
        if not baloes:
            raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: bloco vazio: {nome}")
        if len(baloes) > MAX_BALOES_ROTEIRO:
            raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: mais de {MAX_BALOES_ROTEIRO} balões: {nome}")
        try:
            chaves = {c for b in baloes for _, c, _, _ in string.Formatter().parse(b) if c is not None}
        except ValueError:
            raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: chave sem par em: {nome}") from None
        if chaves != CHAVES_DO_ROTEIRO[nome]:
            raise RuntimeError(
                f"{ARQUIVO_ROTEIRO.name}: {nome} usa {sorted(chaves)}, esperado {sorted(CHAVES_DO_ROTEIRO[nome])}"
            )
        blocos[nome] = baloes
    faltando = sorted(set(CHAVES_DO_ROTEIRO) - set(blocos))
    if faltando:
        raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: falta o bloco: {', '.join(faltando)}")
    lancamento = blocos["lancamento"]
    if len(lancamento) != 1 or "\n" in lancamento[0] or len(lancamento[0]) > MAX_LANCAMENTO:
        raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: lancamento deve ser só o nome, numa linha")
    if blocos["explicacao"].count(BALAO_DO_ANUNCIO) != 1:
        raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: explicacao precisa de {BALAO_DO_ANUNCIO} sozinho num balão")
    _conferir_travas_do_roteiro(blocos)
    return blocos


def _conferir_travas_do_roteiro(blocos: dict[str, list[str]]) -> None:
    exemplos = {**_EXEMPLOS_DO_ROTEIRO, "lancamento": blocos["lancamento"][0]}
    textos = {
        "lancamento": blocos["lancamento"],
        "anuncio": blocos["anuncio"],
        "explicacao": [b for b in blocos["explicacao"] if b != BALAO_DO_ANUNCIO],
    }
    for nome in ("abertura", "abertura_depois_da_boas_vindas"):
        textos[nome] = [b.format(**exemplos) for b in blocos[nome]]
    for nome, baloes in textos.items():
        for balao in baloes:
            verificacao = check_outbound(balao)
            if not verificacao.allowed:
                raise RuntimeError(f"{ARQUIVO_ROTEIRO.name}: {nome} quebra a trava {verificacao.rule}")
