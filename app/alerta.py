"""Alerta para a Corretora Branca a cada passagem de conversa (ADR 0005).

O lead recebe a ponte; a corretora recebe aqui, no WhatsApp dela, o número
do lead, o motivo e, na visita, dia, horário e local (no sem_horario, a
preferência do lead), para assumir sem ter
que ler a conversa inteira.

Variáveis de ambiente, opcionais, em E.164 (validadas na subida):
- ALERTA_NUMERO: quem recebe o alerta. Vazia, nenhum alerta sai.
- ALERTA_REMETENTE: número da YCloud que envia o alerta. Vazia, vale
  WHATSAPP_NUMERO_EMPRESA.

Mensagem de texto livre só chega se quem recebe falou com o remetente nas
últimas 24 h (janela de atendimento do WhatsApp); fora dela a YCloud recusa,
e a falha vai para o log sem atrapalhar a ponte.
"""

import os
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

from app import ycloud
from app.elegibilidade import mascarar
from app.ycloud import E164

# O que a corretora lê em cada motivo (valores de HandoffReason).
MOTIVOS = {
    "name_restriction": "restrição no nome ou dívida",
    "self_employed": "renda de autônomo ou informal",
    "special_case": "caso especial (aposentado, pensionista, servidor ou já tem imóvel)",
    "human_request": "pediu para falar com você",
    "documents": "mandou documentos",
    "rascunho_bloqueado": "a IA escreveu algo travado (preço, prazo ou crédito) e a resposta não saiu",
    "visita_escolhida": "escolheu a visita, falta confirmar",
    "insistiu_em_valor": "insistiu em saber valores",
    "irritado": "ficou irritado com o atendimento",
    "sem_horario": "nenhum horário oferecido serviu; combine o horário com o cliente",
}

EnviarDe = Callable[..., Awaitable[str]]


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


def texto_do_alerta(telefone: str, motivo: str, detalhe: dict[str, str] | None = None) -> str:
    linhas = [
        "Passagem do agente 🔔",
        f"Lead: {telefone} (https://wa.me/{telefone.lstrip('+')})",
        f"Motivo: {MOTIVOS.get(motivo, motivo)}",
    ]
    if detalhe and "local" in detalhe:
        linhas.append(f"Visita: {detalhe['dia']}, às {detalhe['horario']}, no plantão de {detalhe['local']}")
    elif detalhe and "preferencia" in detalhe:
        linhas.append(f"Prefere: {detalhe['preferencia']}")
    return "\n".join(linhas)


async def alertar_corretora(
    telefone: str,
    motivo: str,
    detalhe: dict[str, str] | None = None,
    *,
    enviar: EnviarDe | None = None,
    ambiente: Mapping[str, str] | None = None,
) -> None:
    """Manda o alerta, se configurado. Erro de envio sobe para quem chama registrar."""
    config = ler_configuracao(ambiente)
    if config.numero is None:
        print(f"Alerta: ALERTA_NUMERO vazio, nada enviado {mascarar(telefone)}")
        return
    if config.numero == config.remetente:
        # Mandar para si mesmo não notifica ninguém (e a YCloud recusa).
        print(f"Alerta: remetente igual ao destinatário, nada enviado {mascarar(telefone)}")
        return
    await (enviar or ycloud.enviar_texto)(
        config.numero, texto_do_alerta(telefone, motivo, detalhe), remetente=config.remetente
    )
    print(f"Alerta enviado à corretora: {motivo} {mascarar(telefone)}")
