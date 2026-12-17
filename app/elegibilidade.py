"""Trava de elegibilidade: decide se um evento do número principal pode ser processado.

O agente roda no número principal da corretora, com Coexistence (ADR 0006).
Esse número também recebe conversas pessoais, de clientes antigos e
negociações em andamento, que o agente não pode guardar nem responder. Esta
trava roda antes de qualquer gravação no banco.

Função pura: recebe a mensagem e a configuração e devolve a decisão, sem banco
e sem variável de ambiente. A pergunta "esse número já tem conversa?" fica com
o repositório, que confere e grava na mesma transação (ver Decisao).

Variáveis de ambiente (lidas por ler_configuracao):
- AGENTE_MODO: "teste" (padrão), "observacao" ou "producao".
  - teste: grava e responde só aos NUMEROS_LIBERADOS.
  - observacao: grava pela regra de produção (lead de anúncio, conversa
    conhecida e números liberados), mas responde só aos NUMEROS_LIBERADOS.
    Serve para ver no banco os leads reais chegando antes de o agente falar
    com eles.
  - producao: grava e responde a todos os elegíveis.
- NUMEROS_LIBERADOS: números em E.164 separados por vírgula
  (ex.: +5511999998888,+5521988887777).
- ALERTA_NUMERO: número da corretora que recebe os alertas (app/alerta.py).
  Aqui ele importa porque pode mandar os comandos do kill switch
  (app/controle.py), como os NUMEROS_LIBERADOS. Fora isso, o que ele manda
  é ignorado: é a corretora, não um lead.
- WHATSAPP_NUMERO_EMPRESA e ALERTA_REMETENTE: números da própria corretora.
  Mensagem com um deles do outro lado é sempre ignorada.
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, Literal

from app.eventos import Mensagem

MODOS = ("teste", "observacao", "producao")

# E.164: "+", código do país (não começa com 0) e no máximo 15 dígitos.
_E164 = re.compile(r"\+[1-9]\d{7,14}")


class Decisao(str, Enum):
    # Salva a mensagem; cria lead e conversa se ainda não existirem.
    PROCESSAR = "processar"
    # Salva só se o número já tiver conversa no banco; senão não grava nada.
    # Não vira um booleano "tem_conversa" passado para cá porque aí o webhook
    # teria de consultar o banco antes de decidir, e a consulta e a gravação
    # ficariam em transações separadas. Assim o repositório faz as duas juntas,
    # e um número que não é elegível no modo teste nem abre conexão.
    SO_COM_CONVERSA = "so_com_conversa"
    # Não grava nada.
    IGNORAR = "ignorar"


@dataclass(frozen=True)
class Configuracao:
    modo: Literal["teste", "observacao", "producao"] = "teste"
    numeros_liberados: frozenset[str] = frozenset()
    alerta_numero: str | None = None
    # WHATSAPP_NUMERO_EMPRESA e ALERTA_REMETENTE.
    numeros_empresa: frozenset[str] = frozenset()

    def __post_init__(self):
        # Guarda os números já na forma de comparação (ver _chave), seja qual
        # for o jeito de criar a configuração.
        object.__setattr__(
            self, "numeros_liberados", frozenset(_chave(n) for n in self.numeros_liberados)
        )
        object.__setattr__(
            self, "numeros_empresa", frozenset(_chave(n) for n in self.numeros_empresa)
        )
        if self.alerta_numero is not None:
            object.__setattr__(self, "alerta_numero", _chave(self.alerta_numero))


def ler_configuracao(ambiente: Mapping[str, str] | None = None) -> Configuracao:
    """Lê AGENTE_MODO e NUMEROS_LIBERADOS. Valor inválido derruba a subida.

    Erro em vez de cair num padrão: "produção" com acento virar "teste" em
    silêncio faria a corretora achar que o agente quebrou, e um número sem o
    "+55" nunca bateria com o que a YCloud manda. O main.py chama esta função
    na subida, então o Render mantém a versão anterior no ar.
    """
    ambiente = os.environ if ambiente is None else ambiente

    # Variável vazia conta como não definida: no Render é fácil deixar o campo
    # em branco, e o padrão é o modo seguro.
    modo = (ambiente.get("AGENTE_MODO") or "").strip().lower() or "teste"
    if modo not in MODOS:
        raise RuntimeError("AGENTE_MODO deve ser 'teste', 'observacao' ou 'producao'")

    numeros = set()
    itens = (ambiente.get("NUMEROS_LIBERADOS") or "").split(",")
    for posicao, item in enumerate(itens, start=1):
        numero = item.strip()
        if not numero:
            continue  # vírgula sobrando no fim não é erro
        if not _E164.fullmatch(numero):
            # Só a posição na mensagem de erro: o número em si não vai para o log.
            raise RuntimeError(
                f"NUMEROS_LIBERADOS: o item {posicao} não está em E.164 (ex.: +5511912345678)"
            )
        numeros.add(numero)

    return Configuracao(
        modo=modo,
        numeros_liberados=frozenset(numeros),
        alerta_numero=_numero_opcional(ambiente, "ALERTA_NUMERO"),
        numeros_empresa=frozenset(
            n
            for n in (
                _numero_opcional(ambiente, "WHATSAPP_NUMERO_EMPRESA"),
                _numero_opcional(ambiente, "ALERTA_REMETENTE"),
            )
            if n is not None
        ),
    )


def _numero_opcional(ambiente: Mapping[str, str], nome: str) -> str | None:
    """Número de uma variável opcional; vazia vira None, fora do E.164 derruba a subida."""
    numero = (ambiente.get(nome) or "").strip() or None
    if numero is not None and not _E164.fullmatch(numero):
        raise RuntimeError(f"{nome} deve estar em E.164 (ex.: +5511912345678)")
    return numero


def decidir(mensagem: Mensagem, config: Configuracao) -> Decisao:
    """Decide o que o webhook faz com uma mensagem do lead ou eco da corretora.

    Modo teste: só números liberados.
    Modos observacao e producao: números liberados, lead que chegou por anúncio
    e números que já têm conversa no banco. Gravar não é responder: quem pode
    receber resposta é pode_responder.
    """
    chave = _chave(mensagem.telefone)
    liberado = chave in config.numeros_liberados

    # Um número da corretora falando com outro (ex.: o chip do alerta e o
    # principal) nunca vira lead, nem liberado. Pelo telefone, e não só na
    # mensagem recebida: o eco para esses números também fica de fora.
    if chave in config.numeros_empresa:
        return Decisao.IGNORAR
    # A corretora no número dos alertas: o que vale dela são os comandos,
    # já tratados antes no webhook. O resto é conversa dela, não de lead.
    if chave == config.alerta_numero and not liberado:
        return Decisao.IGNORAR

    if mensagem.autor == "corretora":
        # Eco: a corretora escreveu pelo app. Pelo número principal ela fala
        # com família, amigos e clientes antigos, então o eco só atualiza
        # conversa que o agente já tem e nunca cria lead. Nem número liberado
        # muda isso: no teste, quem testa escreve primeiro.
        if config.modo == "teste" and not liberado:
            return Decisao.IGNORAR
        return Decisao.SO_COM_CONVERSA

    if liberado:
        return Decisao.PROCESSAR
    if config.modo == "teste":
        return Decisao.IGNORAR
    if veio_de_anuncio(mensagem.origem_anuncio):
        return Decisao.PROCESSAR
    return Decisao.SO_COM_CONVERSA


def pode_responder(telefone: str, config: Configuracao) -> bool:
    """True quando o agente pode responder a esse número (a mensagem já foi gravada).

    Só producao responde a todos os elegíveis. Teste e observacao respondem só
    aos números liberados: em observacao o lead de anúncio é gravado, mas quem
    responde é a corretora, como antes do agente.
    """
    return config.modo == "producao" or _chave(telefone) in config.numeros_liberados


def pode_comandar(telefone: str, config: Configuracao) -> bool:
    """True quando esse número pode mandar os comandos do kill switch.

    ALERTA_NUMERO é a corretora; NUMEROS_LIBERADOS são quem testa o agente.
    Vale em qualquer modo: desligar o agente não pode depender de ele estar
    em produção.
    """
    chave = _chave(telefone)
    return chave in config.numeros_liberados or chave == config.alerta_numero


def veio_de_anuncio(referral: dict[str, Any] | None) -> bool:
    """True quando a mensagem traz os dados de um anúncio de clique para o WhatsApp.

    A Meta só manda "referral" quando a pessoa clica num anúncio que abre o
    WhatsApp. "source_type" é "ad" ou "post" (anúncio feito a partir de um post
    impulsionado): os dois são anúncio pago. "ctwa_clid" é o id do clique, e
    aceitar só ele cobre um referral que venha sem source_type.
    Exemplo: tests/exemplos_ycloud/inbound_anuncio.json.
    """
    if not referral:
        return False
    return referral.get("source_type") in ("ad", "post") or bool(referral.get("ctwa_clid"))


def mascarar(telefone: str | None) -> str:
    """Esconde o meio do número para o log: +5511999998888 vira +55119****8888.

    Ficam país, DDD, primeiro dígito e os 4 últimos: dá para a corretora
    reconhecer de quem é, sem o número inteiro ficar nos logs do Render.
    Número curto demais para esconder ao menos 3 dígitos sai todo mascarado.
    """
    if not telefone or len(telefone) < 13:
        return "****"
    return f"{telefone[:6]}****{telefone[-4:]}"


def _chave(telefone: str) -> str:
    """Forma usada só para comparar com NUMEROS_LIBERADOS.

    O WhatsApp manda alguns celulares brasileiros antigos sem o nono dígito
    (+551199998888 em vez de +5511999998888). Sem isso, um número liberado
    chegaria no outro formato e seria barrado no teste. Tira o 9 só quando o
    dígito seguinte é de 6 a 9 (faixa dos celulares de 8 dígitos), para nunca
    confundir com um fixo, que começa de 2 a 5.
    """
    if len(telefone) == 14 and telefone.startswith("+55") and telefone[5] == "9" and telefone[6] in "6789":
        return telefone[:5] + telefone[6:]
    return telefone
