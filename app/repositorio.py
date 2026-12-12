"""Acesso ao banco: PostgreSQL no Neon, com psycopg 3.

As regras de estado da conversa ficam aqui, no SQL, para valerem também
quando a YCloud reenvia o mesmo evento ou manda dois ao mesmo tempo.
"""

import os
from enum import Enum

import psycopg
from psycopg.types.json import Jsonb

from app.eventos import Mensagem


class Resultado(str, Enum):
    SALVA = "salva"
    # O wamid já estava salvo (a YCloud reenviou o evento): nada mudou.
    REPETIDA = "repetida"
    # Exigia conversa e o número não tem: nada foi gravado.
    SEM_CONVERSA = "sem_conversa"


def url_do_banco() -> str:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL não configurada")
    return url


def conectar(url: str | None = None) -> psycopg.Connection:
    return psycopg.connect(
        url or url_do_banco(),
        # autocommit + conexao.transaction(): cada bloco abre e fecha a própria
        # transação, sem depender de uma transação implícita deixada aberta.
        autocommit=True,
        # Sem prepared statements: com uma conexão por evento eles nunca seriam
        # reaproveitados, e assim o endpoint com pooler do Neon (PgBouncer)
        # funciona sem surpresa.
        prepare_threshold=None,
        # O Neon pode estar suspenso e levar alguns segundos para acordar; mais
        # que isso é falha, e é melhor devolver erro para a YCloud reenviar.
        connect_timeout=10,
    )


def salvar(mensagem: Mensagem, exigir_conversa: bool = False) -> Resultado:
    """Abre uma conexão, salva a mensagem e fecha. É o que o webhook chama."""
    # Uma conexão por evento, sem pool: no piloto chegam poucas mensagens por
    # minuto, e o Neon suspende o banco ocioso, o que derrubaria as conexões
    # guardadas num pool. Se o volume crescer, trocar por psycopg_pool.
    with conectar() as conexao:
        return salvar_mensagem(conexao, mensagem, exigir_conversa)


def salvar_mensagem(
    conexao: psycopg.Connection, mensagem: Mensagem, exigir_conversa: bool = False
) -> Resultado:
    """Salva lead, mensagem e conversa numa transação só.

    Com exigir_conversa, só grava se o número já tiver conversa no banco
    (Decisao.SO_COM_CONVERSA da trava de elegibilidade).
    """
    # O eco sempre exige conversa, mesmo que quem chamou não peça: no número
    # principal a corretora fala com quem não é lead, e o eco nunca pode criar
    # lead (ADR 0006). A trava de elegibilidade já pede isso; aqui é a segunda
    # barreira, no lugar onde a gravação acontece.
    exigir_conversa = exigir_conversa or mensagem.autor == "corretora"

    with conexao.transaction():
        if exigir_conversa:
            # Na mesma transação da gravação, para a resposta valer para o que
            # é gravado logo abaixo. Conversa nunca é apagada pelo serviço,
            # então não precisa de lock.
            existe = conexao.execute(
                "SELECT 1 FROM conversas WHERE telefone = %s", (mensagem.telefone,)
            ).fetchone()
            if existe is None:
                return Resultado.SEM_CONVERSA

        if mensagem.autor == "lead":
            # Lead novo é criado; lead existente só tem os campos vazios
            # completados, nunca sobrescritos. Mantém a primeira origem de
            # anúncio do lead, e o nome aparece quando o perfil passa a trazê-lo.
            # O eco não passa aqui: ele só chega com conversa, e conversa
            # sempre tem lead (chave estrangeira).
            conexao.execute(
                """
                INSERT INTO leads (telefone, nome, origem_anuncio)
                VALUES (%s, %s, %s)
                ON CONFLICT (telefone) DO UPDATE SET
                    nome = COALESCE(leads.nome, EXCLUDED.nome),
                    origem_anuncio = COALESCE(leads.origem_anuncio, EXCLUDED.origem_anuncio)
                """,
                (
                    mensagem.telefone,
                    mensagem.nome,
                    Jsonb(mensagem.origem_anuncio) if mensagem.origem_anuncio else None,
                ),
            )

        # ON CONFLICT DO NOTHING + RETURNING: se o wamid já existe, não volta
        # linha. É atômico, então dois reenvios simultâneos também não duplicam.
        nova = conexao.execute(
            """
            INSERT INTO mensagens (wamid, telefone, autor, tipo, texto, recebida_em)
            VALUES (%s, %s, %s, %s, %s, COALESCE(%s, now()))
            ON CONFLICT (wamid) DO NOTHING
            RETURNING id
            """,
            (
                mensagem.wamid,
                mensagem.telefone,
                mensagem.autor,
                mensagem.tipo,
                mensagem.texto,
                mensagem.recebida_em,
            ),
        ).fetchone()

        # Evento repetido não mexe na conversa. Importa no eco: se a corretora
        # já reativou o agente e a YCloud reenvia um eco antigo, o agente não
        # pode voltar a ficar em silêncio por causa disso.
        if nova is None:
            return Resultado.REPETIDA

        if mensagem.autor == "corretora":
            # Documento 04: depois que a corretora assume, o agente fica em
            # silêncio até ser reativado. UPDATE, e não INSERT: a conversa já
            # existe (conferido acima). O WHERE faz atualizado_em marcar
            # quando ela assumiu, e não a última mensagem dela.
            conexao.execute(
                """
                UPDATE conversas
                SET estado = 'corretora', atualizado_em = now()
                WHERE telefone = %s AND estado <> 'corretora'
                """,
                (mensagem.telefone,),
            )
        else:
            # Mensagem do lead só cria a conversa. Se a corretora já assumiu,
            # continua com ela: o lead escrever de novo não reativa o agente.
            conexao.execute(
                """
                INSERT INTO conversas (telefone, estado)
                VALUES (%s, 'agente')
                ON CONFLICT (telefone) DO NOTHING
                """,
                (mensagem.telefone,),
            )
    return Resultado.SALVA


def estado_da_conversa(conexao: psycopg.Connection, telefone: str) -> str | None:
    linha = conexao.execute(
        "SELECT estado FROM conversas WHERE telefone = %s", (telefone,)
    ).fetchone()
    return linha[0] if linha else None
