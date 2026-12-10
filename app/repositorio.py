"""Acesso ao banco: PostgreSQL no Neon, com psycopg 3.

As regras de estado da conversa ficam aqui, no SQL, para valerem também
quando a YCloud reenvia o mesmo evento ou manda dois ao mesmo tempo.
"""

import os

import psycopg
from psycopg.types.json import Jsonb

from app.eventos import Mensagem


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


def salvar(mensagem: Mensagem) -> bool:
    """Abre uma conexão, salva a mensagem e fecha. É o que o webhook chama."""
    # Uma conexão por evento, sem pool: no piloto chegam poucas mensagens por
    # minuto, e o Neon suspende o banco ocioso, o que derrubaria as conexões
    # guardadas num pool. Se o volume crescer, trocar por psycopg_pool.
    with conectar() as conexao:
        return salvar_mensagem(conexao, mensagem)


def salvar_mensagem(conexao: psycopg.Connection, mensagem: Mensagem) -> bool:
    """Salva lead, mensagem e conversa numa transação só.

    Devolve False quando o wamid já estava salvo (evento repetido): nesse caso
    nada muda.
    """
    with conexao.transaction():
        # Lead novo é criado; lead existente só tem os campos vazios
        # completados, nunca sobrescritos. Isso cobre o caso em que a
        # corretora escreve primeiro (o eco não traz nome nem anúncio) e o lead
        # responde depois, e mantém a primeira origem de anúncio do lead.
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
            return False

        if mensagem.autor == "corretora":
            # Documento 04: depois que a corretora assume, o agente fica em
            # silêncio até ser reativado. O WHERE faz atualizado_em marcar
            # quando ela assumiu, e não a última mensagem dela.
            conexao.execute(
                """
                INSERT INTO conversas (telefone, estado)
                VALUES (%s, 'corretora')
                ON CONFLICT (telefone) DO UPDATE SET
                    estado = 'corretora',
                    atualizado_em = now()
                WHERE conversas.estado <> 'corretora'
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
    return True


def estado_da_conversa(conexao: psycopg.Connection, telefone: str) -> str | None:
    linha = conexao.execute(
        "SELECT estado FROM conversas WHERE telefone = %s", (telefone,)
    ).fetchone()
    return linha[0] if linha else None
