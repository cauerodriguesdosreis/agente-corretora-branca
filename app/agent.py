"""Agente: monta a conversa para a IA e passa a resposta pelos guardrails.

Contrato dos evals (tests/test_evals.py): respond(messages, history=None,
llm=None) devolve um Turno com .text e .handoff.

Ordem fixa, com as regras de negócio fora da IA (app/guardrails.py):
1. check_inbound nas mensagens novas do lead. Com motivo de passagem, a IA
   nem é chamada: quem continua é a corretora. Sem passagem, no primeiro
   contato vai a abertura fixa do roteiro (app/roteiro.py), também sem IA.
   Depois dela, quem só pede a visita recebe PERGUNTA_DO_PERIODO, sem IA
   (atalho_da_visita).
2. IA com o prompt de sistema, o histórico e as mensagens novas, podendo
   consultar as ferramentas (app/ferramentas.py) por até MAX_RODADAS_FERRAMENTAS
   rodadas; na seguinte, tool_choice "none" obriga a responder em texto.
   passar_para_corretora válida encerra o turno: vai a ponte do motivo.
   insistiu_em_valor só vale da 3ª pergunta de valor do lead em diante (ou
   na 2ª com recusa dos caminhos); antes, o erro volta para a IA.
   consultar_horarios_plantao só vale com o período dito pelo lead (ou já
   perguntado a ele, ou para dizer o endereço); antes, volta erro. Ela
   entrega uma etapa por vez, e visita_escolhida só passa com o horário e o
   plantão que o lead escolheu: quem lê isso da conversa é app/escolha.py.
   explicar_programa válida também: vai a explicação de roteiro.md, com o
   balão da IA antes, se houver. Pergunta 3 sem a ferramenta, com a
   explicação ainda não enviada, vira a explicação. Se o
   lead pediu a visita nas mensagens novas, nenhuma das duas vale: a
   ferramenta volta erro, e a pergunta 3 dá lugar à do período.
   registrar_lead só confere os dados do lead; quem grava é o atendimento,
   com o Turno.lead. Uma rodada só dela não gasta as MAX_RODADAS_FERRAMENTAS
   (uma vez por turno), e junto com texto pronto nem gasta chamada nova.
   O que ela não registrar e o lead disse com todas as letras ("só no meu
   nome", "sou registrada") o código completa (app/ficha.py).
   Se a IA consultou os documentos e mandou a lista, quem monta a mensagem
   é o código (montar_lista): o texto legível dela antes, a abertura com a
   lista inteira da ferramenta e o fechamento.
   Antes de tudo isso, o parêntese explicativo sai (tirar_parenteses).
   Texto quebrado (balão sem letra nem número, ou com mais pontuação do que
   eles; app/legibilidade.py) não sai: a IA é chamada mais uma vez, sem ferramentas, e, se quebrar de novo,
   vai a ponte do rascunho bloqueado.
3. check_outbound no texto final. Bloqueado, o texto não sai daqui: vai a
   ponte do motivo. Resultado de ferramenta nunca vai direto ao lead: só a
   resposta final da IA ou a ponte fixa.
"""

import json
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any, Protocol

from app import ferramentas, metricas, roteiro
from app import llm as llm_modulo
from app.ficha import dados_inequivocos
from app.guardrails import SAO_PAULO, HandoffReason, check_inbound, check_outbound
from app.legibilidade import sem_perguntas, termina_frase, texto_quebrado, trecho_legivel
from app.privacidade import remover_cpf
from app.prompts import BOAS_VINDAS, CAMPOS_POR_MOTIVO, ponte, prompt_do_sistema
from app.visita import pede_visita, so_pede_visita

MAX_BALOES = 3
# Regra que vai ao log quando a IA devolve texto quebrado duas vezes.
TEXTO_QUEBRADO = "texto_quebrado"
# Antes da ponte, quando a passagem vem já na primeira mensagem (MEI,
# restrição, pedido de falar com ela): fixa e fora do limite de MAX_BALOES.
# Sem passagem, o primeiro contato recebe a abertura do roteiro.
APRESENTACAO = (
    "Oie! Aqui é o Cauê, assistente virtual da Corretora Branca 😊 "
    "Se preferir falar direto com ela, é só me pedir!"
)
# Uma rodada costuma bastar (ex.: regiões); duas cobrem "regiões e horários".
# Mais que isso é a IA andando em círculo, e cada rodada é uma requisição a
# mais na cota do provedor e segundos a mais com o lead esperando.
MAX_RODADAS_FERRAMENTAS = 2
# Uma rodada só de registrar_lead fica fora das MAX_RODADAS_FERRAMENTAS, mas
# só uma: sem isso, anotar a renda tirava a vez de consultar a agenda.
RODADAS_SO_DE_REGISTRO = 1
PREFIXO_CORRETORA = "(mensagem da corretora) "
# Mídias que podem ser documento (foto do RG, PDF do holerite): check_inbound
# trata como envio de documentos e a corretora assume.
TIPOS_ANEXO = ("image", "document")

_LINHA_EM_BRANCO = re.compile(r"\n\s*\n")
# Hífens e espaços especiais que alguns modelos usam no lugar dos comuns.
# Trocados antes do check_outbound para a trava ver o mesmo texto que o lead.
_TROCAS = str.maketrans({"\u2010": "-", "\u2011": "-", "\u00a0": " ", "\u2009": " ", "\u202f": " "})
# Invisíveis que alguns modelos soltam no texto (U+200B, U+2060, U+FEFF). O
# U+200D fica: é ele que junta emojis como 👩‍💻.
_INVISIVEIS = re.compile("[\u200b\u2060\ufeff]")
_ESPACO_NO_FIM_DA_LINHA = re.compile(r"[ \t]+$", re.MULTILINE)
# Marcador que a IA põe antes do item ("- ", "• ", "1. ", "*"): fora da comparação.
_MARCADOR_DE_ITEM = re.compile(r"^[\s\-–•*·]*(\d+[.)]\s*)?")
CONSULTAR_DOCUMENTOS = "consultar_documentos"
PASSAR_PARA_CORRETORA = "passar_para_corretora"
# Abertura do exemplo do sistema.md, para a lista não chegar ao lead sem contexto.
ABERTURA_DA_LISTA = "Maravilha! Vou te passar o que é necessário:"
# Abertura que a IA já escreveu, na última frase antes da lista. "Pode mandar os
# documentos por aqui sim!" responde ao lead e não abre a lista.
_ABERTURA_DA_IA = re.compile(
    r":\W*$|\b(segue|seguem|vou te (passar|mandar|enviar)|te passo|aqui (esta|estao|vai|vao) (a|os)|"
    r"(voce )?(vai |vou )?precisar? (de|desses|destes))\b[^.!?]*[.!?]?\W*$"
)
_SO_INTERJEICAO = re.compile(
    r"((maravilha|perfeito|otimo|otima|certo|claro|beleza|combinado|show|legal|ta joia|ta bom|que bom|sim|ok|pode sim)( |$))*"
)
# Única pergunta depois da lista: a IA emendava a pergunta 5 depois dela.
FECHAMENTO_DA_LISTA = "Consegue me mandar por aqui mesmo?"
# Resposta a quem só pede a visita (atalho_da_visita): a do exemplo do sistema.md.
PERGUNTA_DO_PERIODO = "Perfeito! Fica melhor pra você de manhã, à tarde ou à noite?"
# Resposta à pergunta 1 que já conta um contato anterior ("já fiz análise e
# reprovou por restrição"): se ela mesma passa a conversa, a IA não roda e o
# código anota o contato, com o texto do lead como motivo.
_PERGUNTA_1 = "primeiro contato"
_CONTATO_ANTERIOR = re.compile(
    r"\bja (fiz|visitei|fui|conversei|falei|mandei|enviei|tive|passei|tentei|dei entrada)\b"
    r"|\boutr[oa]s? (corretor|corretora|imobiliaria)|\breprov"
)
MAX_MOTIVO_NA_PASSAGEM = 200
# Pergunta 3 com as palavras do roteiro ou parecidas: "apenas em seu nome",
# "juntar a renda com mais alguém".
_PERGUNTA_3 = re.compile(
    r"\b(apenas|so|somente) (em|no) seu nome\b|\bjuntar (a |sua )?renda com (mais alguem|outra pessoa|alguem)"
)
# Uma frase com a pontuação do fim: só a que termina em "?" é pergunta.
# "Pode juntar a renda com mais alguém sim" é resposta, não a pergunta 3.
_FRASE = re.compile(r"[^.!?\n]+[.!?]*")
# Trecho entre parênteses, com o espaço antes ("a CNH (ou outro documento com foto)").
_PARENTESE = re.compile(r"[ \t]*\([^()\n]*\)")


class MensagemDaConversa(Protocol):
    """Uma mensagem já gravada (ver repositorio.Registro)."""

    autor: str  # "lead", "agente" ou "corretora"
    tipo: str
    texto: str | None


@dataclass(frozen=True)
class Turno:
    text: str
    handoff: HandoffReason | None = None
    # Regra do check_outbound que bloqueou o rascunho, para o log.
    rule: str | None = None
    baloes: list[str] = field(default_factory=list)
    # O que acompanha a passagem; na visita, {"dia", "horario", "local"}.
    detalhe: dict[str, str] | None = None
    # Nomes das ferramentas chamadas, em ordem, e quantas rodadas houve.
    ferramentas: list[str] = field(default_factory=list)
    rodadas: int = 0
    # Dados que o lead contou neste turno, já conferidos por registrar_lead
    # (só os campos enviados), mais o que app/ficha.py leu das mensagens novas.
    # Vêm também no turno que termina em passagem.
    lead: dict[str, Any] | None = None


def descrever(tipo: str, texto: str | None) -> str:
    """Texto que a IA vê para uma mensagem; mídia sem legenda vira uma descrição.

    Sem isso um áudio chegaria vazio, e a IA responderia a nada. Assim ela
    sabe que veio um áudio e pode pedir para o lead escrever.
    """
    if texto:
        return texto
    return f"(o cliente enviou uma mensagem do tipo {tipo}, sem texto)"


def respond(
    messages: Sequence[str],
    history: Sequence[MensagemDaConversa] | None = None,
    llm: llm_modulo.ClienteLLM | None = None,
    has_attachment: bool = False,
    limite_historico: int | None = None,
    *,
    perfil: str | None = None,
    momento: datetime | None = None,
    historico_completo: Sequence[MensagemDaConversa] | None = None,
) -> Turno:
    """Responde às mensagens novas do lead (as que ainda não tiveram resposta).

    history são as mensagens anteriores da conversa, em ordem; só as últimas
    limite_historico (padrão: LLM_MAX_HISTORY_MESSAGES) vão para a IA. has_attachment indica imagem ou documento
    entre as mensagens novas. perfil é o nome do WhatsApp do lead e momento,
    a hora do envio: só a abertura usa (padrão: sem nome, agora).
    historico_completo é a conversa inteira antes das novas (padrão: history):
    se a explicação já saiu e as perguntas de valor desde a abertura
    dependem do começo dela, que o corte do histórico deixa de fora.

    A ficha do lead (Turno.lead) sai completada com o inequívoco das
    mensagens novas em qualquer turno, também nos que não chamam a IA; o que
    a IA registrou vence.
    """
    turno = _responder(messages, history, llm, has_attachment, limite_historico, perfil, momento, historico_completo)
    ditos = dados_inequivocos(messages)
    return replace(turno, lead={**ditos, **(turno.lead or {})}) if ditos else turno


def _responder(
    messages: Sequence[str],
    history: Sequence[MensagemDaConversa] | None,
    llm: llm_modulo.ClienteLLM | None,
    has_attachment: bool,
    limite_historico: int | None,
    perfil: str | None,
    momento: datetime | None,
    historico_completo: Sequence[MensagemDaConversa] | None,
) -> Turno:
    """O turno sem o complemento da ficha; os parâmetros são os de respond."""
    conversa_inteira = historico_completo if historico_completo is not None else history or ()
    if has_attachment:
        return _passagem(HandoffReason.DOCUMENTS, history or ())
    na_pergunta_1 = responde_a_pergunta_1(history or ())
    for texto in messages:
        motivo = check_inbound(texto, answering_question_1=na_pergunta_1)
        if motivo is not None:
            return _passagem(motivo, history or (), lead=contato_na_resposta_a_pergunta_1(messages, history or ()))
    if precisa_de_abertura(conversa_inteira):
        return _abertura(conversa_inteira, perfil, momento)
    if atalho_da_visita(conversa_inteira, messages):
        print("Visita: pedido direto, pergunta do período sem a IA")
        return Turno(text=PERGUNTA_DO_PERIODO, baloes=[PERGUNTA_DO_PERIODO])

    cliente = llm or llm_modulo.cliente_padrao()
    limite = limite_historico or llm_modulo.ler_limite_historico()
    do_lead = textos_do_lead_que_contam(conversa_inteira, messages)
    ja_explicou = explicacao_enviada(conversa_inteira)
    sem_periodo = erro_de_periodo(conversa_inteira, messages)
    chat = _montar_chat(messages, history or (), limite)
    falas = [(m.autor, m.texto) for m in conversa_inteira]
    conversa = _conversar(cliente, chat, do_lead, messages, ja_explicou, sem_periodo, falas)
    extras = {"ferramentas": conversa.nomes, "rodadas": conversa.rodadas, "lead": conversa.lead or None}
    if conversa.passagem is not None:
        return _passagem_pedida_pela_ia(conversa.passagem, history or (), **extras)
    dados = (conversa, messages, conversa_inteira, history or (), extras)
    turno = _resposta_da_ia(*dados)
    if turno is None:
        print("Resposta: texto quebrado, a IA é chamada mais uma vez")
        conversa.texto = _chamar_de_novo(cliente, chat)
        # Vazia só serve antes da explicação, que é fixa; fora dela, o lead ficaria sem resposta.
        turno = _resposta_da_ia(*dados) if conversa.texto.strip() or conversa.explicacao else None
    if turno is None:
        print("Resposta: texto quebrado de novo, vai a ponte")
        turno = _passagem(HandoffReason.BLOCKED_DRAFT, history or (), rule=TEXTO_QUEBRADO, **extras)
    return turno


def _chamar_de_novo(cliente: llm_modulo.ClienteLLM, chat: list[dict[str, Any]]) -> str:
    """O texto de uma nova chamada com a mesma conversa e os mesmos resultados de ferramenta.

    tool_choice "none", e tool_calls que vierem mesmo assim são ignoradas: as
    ferramentas do turno já rodaram. O texto quebrado sai da conversa, para a
    IA não continuar dele.
    """
    limpo = [
        {**m, "content": None} if m.get("tool_calls") and texto_quebrado(normalizar_saida(m["content"] or "")) else m
        for m in chat
    ]
    return cliente.chamar(limpo, ferramentas.FERRAMENTAS, "none").content or ""


def _resposta_da_ia(
    conversa: "_Conversa",
    messages: Sequence[str],
    conversa_inteira: Sequence[MensagemDaConversa],
    history: Sequence[MensagemDaConversa],
    extras: dict[str, Any],
) -> Turno | None:
    """O texto da IA pelas regras de saída; None se está quebrado e não pode ir ao lead."""
    if conversa.explicacao:
        return _explicacao(conversa.texto, history, extras)
    rascunho = normalizar_saida(conversa.texto)
    if not conversa.ja_explicou and faz_pergunta_3(rascunho) and any(pede_visita(texto) for texto in messages):
        # Sem isto, a pergunta 3 traria a explicação que a ferramenta recusou.
        print("Visita: pergunta 3 tirada, o lead pediu a visita")
        rascunho = _visita_no_lugar_da_pergunta_3(rascunho, periodo_em_aberto(conversa_inteira, messages))
    elif not conversa.ja_explicou and faz_pergunta_3(rascunho):
        # A explicação é texto fixo: a da IA, com a pergunta 3, não sai.
        print("Explicação: pergunta 3 sem a ferramenta, a sequência vai no lugar")
        baloes = roteiro.explicacao()
        return Turno(text="\n\n".join(baloes), baloes=baloes, **extras)
    sem_parenteses = tirar_parenteses(rascunho)
    if sem_parenteses != rascunho:
        # Só o fato: o trecho tirado é texto da IA sobre o lead.
        print("Resposta: parêntese explicativo tirado")
        rascunho = sem_parenteses
    baloes = montar_lista(rascunho, conversa.documentos)
    if baloes is not None:
        # Só o fato: a lista pode ter dado do lead (estado civil).
        print("Documentos: mensagem da lista montada pelo código")
        rascunho = "\n\n".join(baloes)

    # Depois da lista: o que montar_lista já limpou não conta.
    if _quebrado(conversa.texto, rascunho):
        return None

    verificacao = check_outbound(rascunho)
    if not verificacao.allowed:
        return _passagem(HandoffReason.BLOCKED_DRAFT, history, rule=verificacao.rule, **extras)

    if baloes is None:
        baloes = separar_baloes(rascunho)
    return Turno(text="\n\n".join(baloes), baloes=baloes, **extras)


def _quebrado(original: str, limpo: str) -> bool:
    """O texto pronto para sair está quebrado, ou só tinha caracteres invisíveis."""
    return texto_quebrado(limpo) or (bool(original.strip()) and not limpo)


def _explicacao(texto: str, history: Sequence[MensagemDaConversa], extras: dict[str, Any]) -> Turno | None:
    """Balão da IA (resposta a uma pergunta do lead), se houver, e a explicação fixa.

    O balão passa pelas mesmas regras de qualquer resposta: sem parêntese,
    sem a pergunta 3 (que já fecha a explicação) e pelo check_outbound;
    bloqueado, vai a ponte do rascunho bloqueado. None se está quebrado.
    """
    previa = tirar_parenteses(normalizar_saida(texto))
    if _quebrado(texto, previa):
        return None
    antes = [b for b in (tirar_pergunta_3(b) for b in separar_baloes(previa)) if b]
    verificacao = check_outbound("\n\n".join(antes))
    if not verificacao.allowed:
        return _passagem(HandoffReason.BLOCKED_DRAFT, history, rule=verificacao.rule, **extras)
    baloes = [*antes, *roteiro.explicacao()]
    return Turno(text="\n\n".join(baloes), baloes=baloes, **extras)


def textos_do_lead_que_contam(history: Sequence[MensagemDaConversa], messages: Sequence[str | None]) -> list[str | None]:
    """Mensagens do lead para contar as perguntas de valor (insistiu_em_valor).

    Histórico inteiro, e não só o que vai para a IA: a 3ª pergunta conta as
    do começo da conversa. Mas só depois da abertura: a pergunta feita antes
    dela ainda não teve resposta, e o lead que pergunta de novo depois da
    abertura está na 1ª. Conversa sem abertura (de antes do roteiro) conta
    tudo.
    """
    fim_da_abertura = roteiro.ultimo_balao_da_abertura()
    inicio = next(
        (i + 1 for i, m in enumerate(history) if m.autor == "agente" and m.texto in fim_da_abertura),
        0,
    )
    return [m.texto for m in history[inicio:] if m.autor == "lead"] + list(messages)


def erro_de_periodo(history: Sequence[MensagemDaConversa], messages: Sequence[str | None]) -> str | None:
    """Por que consultar_horarios_plantao ainda não vale nesta conversa; None se vale.

    Conversa inteira, também antes da abertura: "quero visitar de manhã" na
    primeira mensagem já diz o período (textos_do_lead_que_contam cortaria).
    """
    ultima_fala: list[str | None] = []
    for mensagem in reversed(history):
        if mensagem.autor == "agente":
            ultima_fala.append(mensagem.texto)
        elif ultima_fala:
            break
    return ferramentas.erro_de_periodo(
        do_lead=[*(m.texto for m in history if m.autor == "lead"), *messages],
        novas=messages,
        do_agente=[m.texto for m in history if m.autor == "agente"],
        ultima_fala=ultima_fala,
    )


def atalho_da_visita(history: Sequence[MensagemDaConversa], messages: Sequence[str | None]) -> bool:
    """O lead só pediu a visita e o período ainda está em aberto: o código pergunta, sem a IA.

    history é a conversa inteira. Com o período resolvido, a visita está
    andando e quem continua é a IA.
    """
    return so_pede_visita(messages) and periodo_em_aberto(history, messages)


def periodo_em_aberto(history: Sequence[MensagemDaConversa], messages: Sequence[str | None]) -> bool:
    """O período não foi dito nem perguntado, e ninguém (agente ou corretora) falou de horário.

    Não é o mesmo que erro_de_periodo: "onde fica?" libera a consulta ao
    plantão, mas o período segue em aberto.
    """
    do_lead = [*(m.texto for m in history if m.autor == "lead"), *messages]
    if any(ferramentas.fala_de_periodo(texto) for texto in do_lead):
        return False
    return not any(
        ferramentas.pergunta_o_periodo(m.texto) or ferramentas.ofereceu_algum_horario(m.texto)
        for m in history
        if m.autor != "lead"
    )


def explicacao_enviada(history: Sequence[MensagemDaConversa]) -> bool:
    """A explicação já saiu nesta conversa (uma vez só)."""
    return roteiro.explicacao_enviada([m.texto for m in history if m.autor == "agente"])


def faz_pergunta_3(texto: str) -> bool:
    """O texto pergunta se o financiamento é só no nome dele ou juntando renda (pergunta 3).

    Só numa frase que termina em "?": a resposta "pode juntar a renda com
    mais alguém sim" não é a pergunta.
    """
    return any(_e_pergunta_3(frase.group()) for frase in _FRASE.finditer(texto))


def tirar_pergunta_3(balao: str) -> str:
    """O balão sem a frase da pergunta 3, que já fecha a explicação; o resto fica."""
    resto = _FRASE.sub(lambda frase: "" if _e_pergunta_3(frase.group()) else frase.group(), balao)
    return "\n".join(" ".join(linha.split()) for linha in resto.splitlines() if linha.strip())


def _visita_no_lugar_da_pergunta_3(rascunho: str, falta_o_periodo: bool) -> str:
    """O rascunho sem a pergunta 3 e, se ainda falta o período, com a pergunta dele no fim.

    Só a pergunta 3 no rascunho e o período já dito: fica como a IA escreveu,
    porque o lead não pode ficar sem resposta.
    """
    baloes = [b for b in (tirar_pergunta_3(b) for b in _LINHA_EM_BRANCO.split(rascunho)) if b]
    if falta_o_periodo and not any(ferramentas.pergunta_o_periodo(b) for b in baloes):
        baloes.append(PERGUNTA_DO_PERIODO)
    return "\n\n".join(baloes) or rascunho


def _e_pergunta_3(frase: str) -> bool:
    return frase.rstrip().endswith("?") and bool(_PERGUNTA_3.search(_dobrar(frase)))


def _abertura(history: Sequence[MensagemDaConversa], perfil: str | None, momento: datetime | None) -> Turno:
    """Abertura fixa do roteiro, sem IA. O que o lead perguntou fica para o turno seguinte."""
    depois_da_boas_vindas = any(_e_boas_vindas(m) for m in history)
    baloes = roteiro.abertura(
        roteiro.primeiro_nome(perfil), momento or datetime.now(SAO_PAULO), depois_da_boas_vindas
    )
    return Turno(text="\n\n".join(baloes), baloes=baloes)


def _passagem(
    motivo: HandoffReason,
    history: Sequence[MensagemDaConversa],
    detalhe: dict[str, str] | None = None,
    **extras: Any,
) -> Turno:
    """Turno de passagem: os balões são a ponte fixa do motivo (app/prompts/pontes.md).

    Nada da IA vai ao lead: o rascunho bloqueado é descartado e só a ponte
    sai. No primeiro contato, a apresentação vem antes dela.
    """
    baloes = ponte(motivo, detalhe)
    if primeiro_contato(history):
        baloes = [APRESENTACAO, *baloes]
    return Turno(text="\n\n".join(baloes), handoff=motivo, baloes=baloes, detalhe=detalhe, **extras)


def _passagem_pedida_pela_ia(
    pedido: dict[str, str], history: Sequence[MensagemDaConversa], **extras: Any
) -> Turno:
    """Passagem pela ferramenta. Dia, horário e local já vêm conferidos com a agenda,
    e a preferência do sem_horario, com o tamanho.

    Ainda assim a ponte preenchida passa pelo check_outbound, porque leva
    texto que veio da IA; bloqueada, vai a ponte do rascunho bloqueado.
    """
    motivo = HandoffReason(pedido["passagem"])
    detalhe = {k: pedido[k] for k in CAMPOS_POR_MOTIVO.get(motivo.value, ())} or None
    turno = _passagem(motivo, history, detalhe, **extras)
    verificacao = check_outbound(turno.text)
    if not verificacao.allowed:
        return _passagem(HandoffReason.BLOCKED_DRAFT, history, rule=verificacao.rule, **extras)
    return turno


def normalizar_saida(texto: str) -> str:
    """Tira caracteres invisíveis e espaço no fim das linhas; hífens e espaços especiais viram os comuns."""
    return _ESPACO_NO_FIM_DA_LINHA.sub("", _INVISIVEIS.sub("", texto).translate(_TROCAS)).strip()


def responde_a_pergunta_1(history: Sequence[MensagemDaConversa]) -> bool:
    """A última fala do agente foi a pergunta 1 (já visitou, fez análise ou é o primeiro contato)."""
    ultima = next((m for m in reversed(history) if m.autor == "agente"), None)
    return ultima is not None and _PERGUNTA_1 in _dobrar(ultima.texto or "")


def contato_na_resposta_a_pergunta_1(
    messages: Sequence[str], history: Sequence[MensagemDaConversa]
) -> dict[str, Any] | None:
    """Contato anterior contado na resposta à pergunta 1, para a passagem que não chama a IA.

    Só quando a última fala do agente foi a pergunta 1. O motivo é o texto do
    lead, sem CPF e curto, porque vai no alerta da corretora.
    """
    if not responde_a_pergunta_1(history):
        return None
    texto = " ".join(" ".join(messages).split())
    if not _CONTATO_ANTERIOR.search(_dobrar(texto)):
        return None
    motivo = remover_cpf(texto)
    if len(motivo) > MAX_MOTIVO_NA_PASSAGEM:
        motivo = motivo[: MAX_MOTIVO_NA_PASSAGEM - 1].rstrip() + "…"
    return {"contato_anterior": True, "motivo_contato_anterior": motivo}


def precisa_de_abertura(history: Sequence[MensagemDaConversa]) -> bool:
    """Ninguém da corretora falou ainda, fora a boas-vindas da noite.

    Quem recebeu só a boas-vindas recebe a abertura de manhã, sem a
    apresentação (abertura_depois_da_boas_vindas).
    """
    return not any(m.autor in ("agente", "corretora") and not _e_boas_vindas(m) for m in history)


def _e_boas_vindas(mensagem: MensagemDaConversa) -> bool:
    return mensagem.autor == "agente" and mensagem.texto == BOAS_VINDAS


def primeiro_contato(history: Sequence[MensagemDaConversa]) -> bool:
    """Nem o agente nem a corretora falaram ainda nesta conversa.

    A boas-vindas de fora do horário conta como fala do agente: quem já a
    recebeu não ganha uma segunda apresentação.
    """
    return not any(m.autor in ("agente", "corretora") for m in history)


@dataclass
class _Conversa:
    texto: str = ""
    nomes: list[str] = field(default_factory=list)
    # Rodadas de ferramentas que houve, inclusive a só de registro.
    rodadas: int = 0
    passagem: dict[str, str] | None = None
    # explicar_programa válida: o turno acaba e vai a explicação fixa.
    explicacao: bool = False
    # A explicação já saiu na conversa: explicar_programa volta erro.
    ja_explicou: bool = False
    lead: dict[str, Any] = field(default_factory=dict)
    # Linhas que consultar_documentos devolveu neste turno, sem repetir.
    documentos: list[str] = field(default_factory=list)
    # Textos do lead (histórico e novas) e só as novas, para conferir insistiu_em_valor.
    do_lead: Sequence[str | None] = ()
    novas: Sequence[str | None] = ()
    # Erro para consultar_horarios_plantao enquanto o lead não disse o período.
    sem_periodo: str | None = None
    # (autor, texto) da conversa inteira antes das novas: o que o lead escolheu da visita.
    falas: Sequence[tuple[str, str | None]] = ()


def _conversar(
    cliente: llm_modulo.ClienteLLM,
    chat: list[dict[str, Any]],
    do_lead: Sequence[str | None] = (),
    novas: Sequence[str | None] = (),
    ja_explicou: bool = False,
    sem_periodo: str | None = None,
    falas: Sequence[tuple[str, str | None]] = (),
) -> _Conversa:
    """Chama a IA, executa as ferramentas que ela pedir e devolve o texto final.

    Uma chamada válida de passar_para_corretora encerra o turno ali: a IA não
    é chamada de novo e quem fala com o lead é a ponte. registrar_lead que
    vem junto com texto pronto (ou com tool_choice "none") é anotado sem
    chamar a IA de novo: o texto é a resposta.
    LimiteDoProvedor e RespostaIncompleta sobem sem tratamento, como antes:
    quem chama (app/atendimento.py) registra e não responde.
    """
    conversa = _Conversa(do_lead=do_lead, novas=novas, ja_explicou=ja_explicou, sem_periodo=sem_periodo, falas=falas)
    # Rodadas que contam para MAX_RODADAS_FERRAMENTAS.
    contadas = 0
    so_de_registro = 0
    while conversa.passagem is None and not conversa.explicacao:
        escolha = "auto" if contadas < MAX_RODADAS_FERRAMENTAS else "none"
        # As ferramentas vão mesmo com "none": há provedor que recusa mensagens
        # role "tool" num pedido sem tools.
        mensagem = cliente.chamar(chat, ferramentas.FERRAMENTAS, escolha)
        chamadas = getattr(mensagem, "tool_calls", None) or []
        if not chamadas:
            break
        so_registro = all(c.function.name == ferramentas.REGISTRAR_LEAD for c in chamadas)
        if escolha == "none" or (so_registro and (mensagem.content or "").strip()):
            # O texto que veio junto (se veio) é a resposta. Com "none", só o
            # registro é aproveitado, por não pedir outra chamada; as outras
            # ferramentas são ignoradas.
            for chamada in chamadas:
                if chamada.function.name == ferramentas.REGISTRAR_LEAD:
                    _executar(chamada, conversa)
            break
        conversa.rodadas += 1
        if so_registro and so_de_registro < RODADAS_SO_DE_REGISTRO:
            so_de_registro += 1
        else:
            contadas += 1
        chat.append(_mensagem_assistant(mensagem.content, chamadas))
        for chamada in chamadas:
            resultado = _executar(chamada, conversa)
            chat.append({"role": "tool", "tool_call_id": chamada.id, "content": resultado})
            conversa.passagem = conversa.passagem or ferramentas.pedido_de_passagem(chamada.function.name, resultado)
            conversa.explicacao = conversa.explicacao or ferramentas.pedido_de_explicacao(
                chamada.function.name, resultado
            )
    if conversa.nomes:
        # Só nomes e contagem: argumentos e resultados podem trazer dados do lead.
        print(f"Ferramentas: rodadas={conversa.rodadas} chamadas={','.join(conversa.nomes)}")
    if conversa.passagem is None:
        conversa.texto = mensagem.content or ""
    return conversa


def _executar(chamada: Any, conversa: _Conversa) -> str:
    """Executa uma tool_call, anota o nome para o log e junta os dados do lead."""
    nome = chamada.function.name
    visita = None
    if nome in ferramentas.FERRAMENTAS_DA_VISITA:
        visita = ferramentas.escolha_da_visita(conversa.falas, conversa.novas)
    if nome == ferramentas.EXPLICAR_PROGRAMA and any(pede_visita(texto) for texto in conversa.novas):
        print("Explicação: recusada, o lead pediu a visita")
        resultado = json.dumps({"erro": ferramentas.ERRO_PEDIU_VISITA}, ensure_ascii=False)
    elif nome == ferramentas.EXPLICAR_PROGRAMA and conversa.ja_explicou:
        # Uma vez por conversa: o erro volta para a IA seguir o roteiro.
        resultado = json.dumps(
            {"erro": "a explicação já foi enviada nesta conversa: siga o roteiro da pergunta seguinte"},
            ensure_ascii=False,
        )
    elif (
        nome == ferramentas.CONSULTAR_HORARIOS
        and conversa.sem_periodo is not None
        # Escolhido o horário ou recusados os plantões, o período não faz falta.
        and visita.horario is None
        and not visita.citado
        and not ferramentas.recusou_os_prioritarios(visita)
    ):
        # A IA inventava o período; sem horário nem local no resultado, ela pergunta.
        print("Plantão: consulta recusada, o lead ainda não disse o período")
        resultado = json.dumps({"erro": conversa.sem_periodo}, ensure_ascii=False)
    else:
        resultado = ferramentas.executar(nome, chamada.function.arguments, visita)
        if nome == PASSAR_PARA_CORRETORA and ferramentas.VISITA in (chamada.function.arguments or "") and '"erro"' in resultado:
            print("Passagem: visita recusada, falta escolha do lead ou não bate com ela")
    pedido = ferramentas.pedido_de_passagem(nome, resultado)
    if pedido is not None and pedido["passagem"] == ferramentas.INSISTIU_EM_VALOR:
        # A IA passava na 1ª pergunta de valor; quem conta é o código. O erro
        # volta para ela responder pelo passo da seção Valor, sem passagem.
        erro = ferramentas.erro_de_insistencia(conversa.do_lead, conversa.novas)
        if erro is not None:
            print("Passagem: insistiu_em_valor recusada antes da 3ª pergunta de valor")
            resultado = json.dumps({"erro": erro}, ensure_ascii=False)
    # Nome inventado pela IA não vai para o log: poderia carregar texto da conversa.
    rotulo = nome if nome in ferramentas.NOMES else "desconhecida"
    # ":vazio" mostra no log quando a IA procurou e não achou, sem
    # expor o que ela procurou.
    if ferramentas.nao_encontrou(resultado):
        rotulo += ":vazio"
    conversa.nomes.append(rotulo)
    metricas.anotar_ferramenta(rotulo)
    # Chamada mais nova vence campo a campo: o lead corrigiu o que disse.
    conversa.lead.update(ferramentas.dados_do_lead(nome, resultado) or {})
    if nome == CONSULTAR_DOCUMENTOS:
        for linha in _linhas_da_lista(resultado):
            if linha not in conversa.documentos:
                conversa.documentos.append(linha)
    return resultado


def _linhas_da_lista(resultado_json: str) -> list[str]:
    """As linhas de 'lista' de um resultado de consultar_documentos; com erro, nenhuma."""
    resultado = json.loads(resultado_json)
    lista = resultado.get("lista") if isinstance(resultado, dict) else None
    return [linha for linha in lista.splitlines() if linha.strip()] if isinstance(lista, str) else []


def _dobrar(texto: str) -> str:
    """Minúsculas, sem acento e sem marcador de item, para comparar documentos."""
    sem_acento = unicodedata.normalize("NFKD", texto).encode("ascii", "ignore").decode().lower()
    return _MARCADOR_DE_ITEM.sub("", sem_acento).strip()


def _nome_do_documento(linha: str) -> str:
    # A ferramenta escreve "documento, observação" ("Extrato do FGTS, se possuir").
    return _dobrar(linha.split(", ", 1)[0])


def tirar_parenteses(texto: str) -> str:
    """Tira da resposta o trecho entre parênteses e o espaço antes dele.

    O sistema.md proíbe parêntese explicativo e a IA repetia: "registrado
    (CLT)", "a CNH (ou outro documento com foto)", e o segundo inventa
    documento. Roda antes do check_outbound, para a trava ver o mesmo texto
    que o lead. Ficam o parêntese de um endereço do plantão ("(Santo
    Amaro)"), conferido com os dados porque o endereço pode vir do
    histórico, e o conteúdo de um item da lista de documentos: a linha vira
    a da planilha ("Extrato do FGTS, se possuir"). Se não sobrar nada, fica
    o original.
    """
    if "(" not in texto:
        return texto
    enderecos = {_dobrar(trecho) for trecho in ferramentas.parenteses_dos_enderecos()}
    documentos = ferramentas.linhas_de_documentos()
    linhas = texto.split("\n")
    itens = _itens_da_lista(linhas, documentos)
    novas = []
    for indice, linha in enumerate(linhas):
        if indice in itens and _PARENTESE.search(linha):
            novas.append(next(d for d in documentos if _nome_do_documento(d) == itens[indice]))
        else:
            novas.append(_PARENTESE.sub(lambda m: m.group() if _dobrar(m.group()) in enderecos else "", linha))
    resultado = "\n".join(novas)
    return resultado if resultado.strip() else texto


def _itens_da_lista(linhas: Sequence[str], documentos: Sequence[str]) -> dict[int, str]:
    """Índice de cada linha que é item da lista, com o nome do documento que casou.

    Item é a linha que começa pelo nome de um documento, sem acento, maiúscula
    nem marcador; vale o nome mais longo ("Certidão de casamento com a
    averbação..." não conta como "Certidão de casamento").
    """
    nomes = sorted({_nome_do_documento(d) for d in documentos} - {""}, key=len, reverse=True)
    achados: dict[int, str] = {}
    for indice, linha in enumerate(linhas):
        # Reticências coladas no item ("…RG/CPF ou CNH") não o escondem.
        dobrada = _dobrar(linha).lstrip(". ")
        nome = next((n for n in nomes if dobrada.startswith(n)), None)
        if nome is not None:
            achados[indice] = nome
    return achados


def montar_lista(texto: str, documentos: Sequence[str]) -> list[str] | None:
    """Os balões da resposta com a lista de documentos; None se a IA não mandou a lista.

    A IA mandava a lista pela metade, sem abertura, com outra pergunta depois
    ou no meio de texto quebrado. Dela só se aproveita o que é frase inteira
    (a resposta a uma pergunta do lead): o que veio antes da lista e, movido
    para lá, o que veio depois, menos as perguntas, porque o fechamento já
    pergunta. A abertura
    dela vale, se houver; senão, entra ABERTURA_DA_LISTA. A lista é sempre a da
    ferramenta, inteira e no balão da abertura. São no máximo três balões, por
    isso não passa por separar_baloes, que juntaria a lista com outro texto.
    """
    if not documentos:
        return None
    linhas = _separar_item_colado(texto.split("\n"), documentos)
    itens = [i for i in _itens_da_lista(linhas, documentos) if not _frase_sobre_documento(linhas[i], documentos)]
    nomes = [_nome_do_documento(d) for d in documentos]
    # A lista toda numa linha só ("Preciso de RG/CPF ou CNH, holerites, ...").
    itens += [i for i, l in enumerate(linhas) if sum(n in _dobrar(l) for n in nomes) >= 3]
    inicio = min(itens, default=len(linhas))
    antes = trecho_legivel("\n".join(linhas[:inicio])).split("\n")
    legivel = [linha for linha in antes if linha and not _pedaco_de_item(linha, documentos)] or [""]
    if inicio == len(linhas) and (legivel != [""] or not any(_pedaco_de_item(l, documentos) for l in linhas)):
        # Sem lista: a IA perguntou antes. Só pedaços ("RG") é lista que se perdeu.
        return None
    abertura = ABERTURA_DA_LISTA
    if _ABERTURA_DA_IA.search(_dobrar(legivel[-1])):
        abertura = legivel.pop()
    legivel += [f for f in _afirmacoes_depois(linhas, itens, documentos) if f not in legivel]
    # "Maravilha!" sozinho antes da abertura seria uma segunda abertura.
    resposta = "\n".join(linha for linha in legivel if linha)
    if _so_interjeicao(resposta):
        resposta = ""
    return [*([resposta] if resposta else []), "\n".join([abertura, *documentos]), FECHAMENTO_DA_LISTA]


def _afirmacoes_depois(linhas: Sequence[str], itens: Sequence[int], documentos: Sequence[str]) -> list[str]:
    """As frases inteiras e afirmativas que a IA escreveu depois da lista."""
    fim = max(itens, default=len(linhas))
    # Lista com um item por balão: a linha em branco não separa a lista do resto.
    lista_espacada = any(not linha.strip() for linha in linhas[min(itens, default=fim) : fim])
    afirmacoes = []
    depois_da_lista = False
    for linha in linhas[fim + 1 :]:
        depois_da_lista = depois_da_lista or not linha.strip()
        frase = trecho_legivel(sem_perguntas(linha))
        if not frase or _so_interjeicao(frase) or _pedaco_de_item(frase, documentos):
            continue
        # Sem ponto no fim e grudado na lista, é documento que a IA inventou.
        if termina_frase(frase) or (depois_da_lista and not lista_espacada):
            afirmacoes.append(frase)
    return afirmacoes


def _frase_sobre_documento(linha: str, documentos: Sequence[str]) -> bool:
    """ "Comprovante de endereço pode ser conta de luz, sim!": responde ao lead, não é item da lista."""
    dobrada = _dobrar(linha)
    nome = max((n for d in documentos if dobrada.startswith(n := _nome_do_documento(d))), key=len, default="")
    # "Extrato do FGTS se possuir." é o item sem a vírgula.
    return bool(nome) and termina_frase(linha) and bool(re.match(r" (?!se\b)[a-z]+", dobrada[len(nome) :]))


def _so_interjeicao(texto: str) -> bool:
    return bool(_SO_INTERJEICAO.fullmatch(" ".join(re.findall(r"[a-z]+", _dobrar(texto)))))


def _separar_item_colado(linhas: Sequence[str], documentos: Sequence[str]) -> list[str]:
    """Linha que termina num item, colado em pontuação ("... …RG/CPF ou CNH"), vira duas."""
    itens = {_dobrar(d) for d in documentos} | {_nome_do_documento(d) for d in documentos}
    novas: list[str] = []
    for linha in linhas:
        corte = next(
            (
                i
                for i in range(1, len(linha))
                if linha[:i].strip() and not linha[:i].rstrip()[-1].isalnum() and _dobrar(linha[i:]) in itens
            ),
            None,
        )
        novas.extend([linha] if corte is None else [linha[:corte], linha[corte:]])
    return novas


def _pedaco_de_item(linha: str, documentos: Sequence[str]) -> bool:
    """A linha é um trecho de um documento da lista ("RG", "Carteira de")."""
    trecho = _dobrar(linha).strip(" .,:;-")
    return bool(trecho) and any(re.search(rf"\b{re.escape(trecho)}\b", _dobrar(d)) for d in documentos)


def _mensagem_assistant(conteudo: str | None, chamadas: Sequence[Any]) -> dict[str, Any]:
    """A vez da IA com tool_calls, montada à mão campo a campo.

    O objeto do SDK traz campos extras (refusal, audio, reasoning...) que
    alguns provedores, como o Groq, recusam de volta na entrada.
    """
    return {
        "role": "assistant",
        "content": conteudo,
        "tool_calls": [
            {
                "id": chamada.id,
                "type": "function",
                "function": {"name": chamada.function.name, "arguments": chamada.function.arguments},
            }
            for chamada in chamadas
        ],
    }


def separar_baloes(texto: str) -> list[str]:
    """Divide a resposta nos balões do WhatsApp (separados por linha em branco).

    O prompt pede no máximo 3. Se a IA mandar mais, o excedente entra no
    terceiro balão em vez de ser descartado: cortar poderia tirar justamente
    a pergunta que leva ao próximo passo.
    """
    partes = [p.strip() for p in _LINHA_EM_BRANCO.split(texto) if p.strip()]
    if len(partes) > MAX_BALOES:
        partes = partes[: MAX_BALOES - 1] + ["\n".join(partes[MAX_BALOES - 1 :])]
    return partes


def _montar_chat(
    messages: Sequence[str], history: Sequence[MensagemDaConversa], limite: int
) -> list[dict[str, Any]]:
    # O prompt de sistema vai sempre; o corte é só no histórico, que é o que
    # cresce e estoura o limite de entrada do provedor.
    # remover_cpf de novo aqui: conversa gravada antes da regra ainda tem CPF.
    chat = [{"role": "system", "content": mensagem_de_sistema()}]
    for anterior in list(history)[-limite:]:
        chat.append(_para_chat(anterior))
    chat.extend({"role": "user", "content": remover_cpf(texto)} for texto in messages)
    return chat


def mensagem_de_sistema() -> str:
    """Prompt do arquivo mais a data de hoje, no fuso de São Paulo.

    Sem a data, a IA não sabe que dia é: dizia "amanhã, segunda" numa
    quarta. O relógio é o mesmo das ferramentas (ferramentas.agora).
    O lançamento do anúncio vem de roteiro.md, para trocar o anúncio num
    lugar só.
    """
    hoje = ferramentas.agora().astimezone(SAO_PAULO)
    return (
        f"{prompt_do_sistema()}\n\nLançamento do anúncio de agora: {roteiro.lancamento()}."
        f"\n\nHoje é {ferramentas.NOMES_DIAS[hoje.weekday()]}, {hoje:%d/%m/%Y}."
    )


def _para_chat(mensagem: MensagemDaConversa) -> dict[str, str]:
    texto = remover_cpf(descrever(mensagem.tipo, mensagem.texto))
    if mensagem.autor == "lead":
        return {"role": "user", "content": texto}
    if mensagem.autor == "corretora":
        # A corretora fala como assistant, para a IA não tratar como fala do
        # lead, mas marcada, para não achar que foi ela mesma quem disse.
        return {"role": "assistant", "content": PREFIXO_CORRETORA + texto}
    return {"role": "assistant", "content": texto}
