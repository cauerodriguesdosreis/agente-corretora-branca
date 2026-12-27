"""Alerta para a Corretora Branca a cada passagem de conversa (ADR 0005).

O lead recebe a ponte; a corretora recebe aqui, no WhatsApp dela, o número
do lead, o motivo e, na visita, dia, horário e local (no sem_horario, a
preferência do lead), para assumir sem ter
que ler a conversa inteira. Se o lead já teve contato antes (visita, análise
ou outro corretor), vai junto, com o motivo que ele contou.

Variáveis de ambiente em E.164 (validadas na subida):
- ALERTA_NUMERO: quem recebe o alerta. Obrigatória com AGENTE_MODO=producao;
  em teste e observacao, vazia, nenhum alerta sai e a subida avisa no log.
- ALERTA_REMETENTE: número da YCloud que envia o alerta. Vazia, vale
  WHATSAPP_NUMERO_EMPRESA.

O alerta sai pelo modelo alerta_passagem, aprovado pela Meta, porque texto
livre só chega se quem recebe falou com o remetente nas últimas 24 h (janela
de atendimento do WhatsApp). Se o modelo for recusado (ainda não aprovado,
nome errado), vai o texto livre, que chega dentro da janela. Falha nos dois
vai para o log sem atrapalhar a ponte.
"""

import asyncio
import os
from collections import defaultdict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from app import repositorio, ycloud
from app.elegibilidade import mascarar
from app.elegibilidade import ler_configuracao as ler_configuracao_do_modo
from app.ycloud import E164

# O que a corretora lê em cada motivo (valores de HandoffReason): o que houve e
# o que falta ela fazer. Sem ponto no fim, que o modelo da Meta já põe.
MOTIVOS = {
    "visita_escolhida": "quer visitar {dia}, às {horario}, no plantão de {local}. Falta você confirmar com o cliente",
    "sem_horario": "quer visitar, mas as opções não serviram. O cliente prefere: {preferencia}. Falta você combinar com ele",
    "documents": "mandou ou vai mandar documentos. Falta você conferir na conversa",
    "human_request": "pediu para falar com você. Falta você responder",
    "name_restriction": "falou de restrição no nome ou dívida. Falta você avaliar e responder",
    "mei": "falou de MEI ou CNPJ. Falta você avaliar e responder",
    "special_case": "é aposentado, pensionista ou servidor, ou já tem imóvel. Falta você avaliar e responder",
    "insistiu_em_valor": "insistiu em saber valores e não recebeu nenhum número. Falta você explicar",
    "irritado": "ficou irritado com o atendimento. Fale com ele assim que puder",
    "rascunho_bloqueado": "mandou uma mensagem que o Cauê não conseguiu responder. Falta você responder",
}

# Modelo cadastrado na YCloud, na conta do remetente. Corpo:
# "Novo atendimento passado para você: {{1}}, número {{2}}. Motivo: {{3}}.
# Abra a conversa com o cliente para continuar."
MODELO = "alerta_passagem"
SEM_NOME = "(sem nome)"
# A Meta recusa variável com quebra de linha, tab ou mais de 4 espaços seguidos.
# 400 cabe o motivo, a visita e o contato anterior com o motivo dele; o corpo
# inteiro do modelo vai até 1024.
MAX_VARIAVEL = 400
CONTATO_ANTERIOR = "Já teve contato antes"

EnviarDe = Callable[..., Awaitable[str]]
BuscarNome = Callable[[str], Awaitable[str | None]]
Contato = tuple[bool | None, str | None]
BuscarContato = Callable[[str], Awaitable[Contato]]


@dataclass(frozen=True)
class ConfiguracaoAlerta:
    numero: str | None
    remetente: str | None


def ler_configuracao(ambiente: Mapping[str, str] | None = None) -> ConfiguracaoAlerta:
    """Lê ALERTA_NUMERO e ALERTA_REMETENTE. Valor fora do E.164 derruba a subida."""
    ambiente = os.environ if ambiente is None else ambiente
    numero = (ambiente.get("ALERTA_NUMERO") or "").strip() or None
    remetente = (ambiente.get("ALERTA_REMETENTE") or "").strip() or None
    for nome, valor in (("ALERTA_NUMERO", numero), ("ALERTA_REMETENTE", remetente)):
        if valor is not None and not E164.fullmatch(valor):
            raise RuntimeError(f"{nome} deve estar em E.164 (ex.: +5511912345678)")
    if remetente is None:
        remetente = (ambiente.get("WHATSAPP_NUMERO_EMPRESA") or "").strip() or None
    return ConfiguracaoAlerta(numero=numero, remetente=remetente)


def conferir_na_subida(ambiente: Mapping[str, str] | None = None) -> ConfiguracaoAlerta:
    """Valida o alerta na subida: em produção, sem ALERTA_NUMERO, derruba.

    A variável já ficou com o nome errado no Render e nenhum alerta saía,
    sem erro nenhum: em produção, passagem sem alerta deixa o lead parado.
    Em teste e observação o alerta é opcional, mas a falta vai para o log.
    """
    config = ler_configuracao(ambiente)
    if config.numero is None:
        if ler_configuracao_do_modo(ambiente).modo == "producao":
            raise RuntimeError("ALERTA_NUMERO é obrigatório com AGENTE_MODO=producao")
        print("Aviso: ALERTA_NUMERO vazio, nenhum alerta de passagem vai sair")
    return config


def motivo_do_alerta(motivo: str, detalhe: dict[str, str] | None = None, contato: Contato = (None, None)) -> str:
    """O motivo como a corretora lê, numa linha, com a visita ou a preferência quando houver,
    e o contato anterior no fim."""
    texto = _texto_do_motivo(motivo, detalhe)
    linha = linha_do_contato(contato)
    return f"{texto}. {linha}" if linha else texto


def _texto_do_motivo(motivo: str, detalhe: dict[str, str] | None) -> str:
    # Detalhe faltando não pode calar o alerta: sai o texto com a falta à vista.
    return MOTIVOS.get(motivo, motivo).format_map(defaultdict(lambda: "(não informado)", detalhe or {}))


def linha_do_contato(contato: Contato) -> str | None:
    """"Já teve contato antes: reprovou por renda" ou nada, se não teve ou não se sabe.

    Sem a palavra "Motivo", que o modelo alerta_passagem já põe no começo da
    variável, e sem ponto final, que o modelo também põe.
    """
    teve, motivo = contato
    if not teve:
        return None
    motivo = (motivo or "").strip().rstrip(".!;,").rstrip()
    return f"{CONTATO_ANTERIOR}: {motivo}" if motivo else CONTATO_ANTERIOR


def variaveis_do_modelo(
    telefone: str,
    nome: str | None,
    motivo: str,
    detalhe: dict[str, str] | None = None,
    contato: Contato = (None, None),
) -> list[str]:
    return [_variavel(nome or SEM_NOME), telefone, _variavel(motivo_do_alerta(motivo, detalhe, contato))]


def _variavel(texto: str) -> str:
    limpo = " ".join(texto.split()) or SEM_NOME
    return limpo if len(limpo) <= MAX_VARIAVEL else limpo[: MAX_VARIAVEL - 1].rstrip() + "…"


def texto_do_alerta(
    telefone: str, motivo: str, detalhe: dict[str, str] | None = None, contato: Contato = (None, None)
) -> str:
    linhas = [
        "Passagem do agente 🔔",
        f"Lead: {telefone} (https://wa.me/{telefone.lstrip('+')})",
        f"Motivo: {_texto_do_motivo(motivo, detalhe)}",
    ]
    linha = linha_do_contato(contato)
    if linha:
        linhas.append(linha)
    return "\n".join(linhas)


async def alertar_corretora(
    telefone: str,
    motivo: str,
    detalhe: dict[str, str] | None = None,
    *,
    enviar: EnviarDe | None = None,
    enviar_modelo: EnviarDe | None = None,
    buscar_nome: BuscarNome | None = None,
    buscar_contato: BuscarContato | None = None,
    ambiente: Mapping[str, str] | None = None,
) -> None:
    """Manda o alerta, se configurado: modelo primeiro, texto se o modelo falhar.

    Erro nos dois sobe para quem chama registrar.
    """
    config = ler_configuracao(ambiente)
    numero = mascarar(telefone)
    if config.numero is None:
        print(f"Alerta: ALERTA_NUMERO vazio, nada enviado {numero}")
        return
    if config.numero == config.remetente:
        # Mandar para si mesmo não notifica ninguém (e a YCloud recusa).
        print(f"Alerta: remetente igual ao destinatário, nada enviado {numero}")
        return
    nome = await (buscar_nome or _nome_no_banco)(telefone)
    contato = await (buscar_contato or _contato_no_banco)(telefone)
    try:
        await (enviar_modelo or ycloud.enviar_modelo)(
            config.numero,
            MODELO,
            variaveis_do_modelo(telefone, nome, motivo, detalhe, contato),
            remetente=config.remetente,
        )
        print(f"Alerta enviado à corretora: {motivo} {numero}")
        return
    except Exception as erro:
        status = getattr(getattr(erro, "response", None), "status_code", None)
        print(f"Alerta: modelo recusado ({type(erro).__name__}{f' status={status}' if status else ''}), vai como texto {numero}")
    await (enviar or ycloud.enviar_texto)(
        config.numero, texto_do_alerta(telefone, motivo, detalhe, contato), remetente=config.remetente
    )
    print(f"Alerta enviado à corretora como texto: {motivo} {numero}")


async def _nome_no_banco(telefone: str) -> str | None:
    # Sem o nome o alerta ainda sai: falha no banco não pode calar o aviso.
    try:
        return await asyncio.to_thread(repositorio.executar, repositorio.nome_do_lead, telefone)
    except Exception as erro:
        print(f"Alerta: nome do lead não lido ({type(erro).__name__}) {mascarar(telefone)}")
        return None


async def _contato_no_banco(telefone: str) -> Contato:
    # Como o nome: sem o contato anterior o alerta ainda sai.
    try:
        return await asyncio.to_thread(repositorio.executar, repositorio.contato_anterior_do_lead, telefone)
    except Exception as erro:
        print(f"Alerta: contato anterior não lido ({type(erro).__name__}) {mascarar(telefone)}")
        return (None, None)
