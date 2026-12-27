"""Acesso ao banco: PostgreSQL no Neon, com psycopg 3.

As regras de estado da conversa ficam aqui, no SQL, para valerem também
quando a YCloud reenvia o mesmo evento ou manda dois ao mesmo tempo.
"""

import os
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from app import andamento as andamento_modulo
from app.andamento import Andamento
from app.controle import Comando, Pendente
from app.eventos import TIPO_REACAO, Mensagem
from app.prompts import BOAS_VINDAS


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


# --- kill switch (ADR 0007) -------------------------------------------------

AVISO_SEM_CONTROLE = (
    "controle_agente sem a linha: o agente conta como desligado. "
    "Rode python scripts/criar_tabelas.py"
)


@dataclass(frozen=True)
class Controle:
    ligado: bool
    # Quando o estado mudou por último.
    desde: datetime
    # No LIGAR e no STATUS: conversas sem resposta (ver conversas_sem_resposta).
    pendentes: tuple[Pendente, ...] = ()
    # O comando trocou o estado. LIGAR com mudou=False: já estava ligado.
    mudou: bool = False


def comandar(comando: Comando, telefone: str, wamid: str, hoje: date | None = None) -> Controle | None:
    """Abre uma conexão, aplica o comando e fecha. É o que o webhook chama."""
    with conectar() as conexao:
        return aplicar_comando(conexao, comando, telefone, wamid, hoje)


def aplicar_comando(
    conexao: psycopg.Connection, comando: Comando, telefone: str, wamid: str, hoje: date | None = None
) -> Controle | None:
    """Aplica PARAR, LIGAR ou STATUS e devolve o estado depois dele.

    None quando o wamid é o do último comando: a YCloud reenviou o evento, e
    nada muda nem é confirmado de novo. Comando que não muda nada (PARAR com
    o agente já desligado) mantém o "desde" e quem desligou.

    hoje: o webhook passa o dia quando o comando chega no horário de
    atendimento. LIGAR com ele marca a retomada da manhã como feita: o LIGAR
    já retoma as mesmas conversas, e a da manhã responderia por cima.
    """
    with conexao.transaction():
        linha = _controle_travado(conexao)
        if linha is None:
            # Sem a linha o agente já contava como desligado; criá-la assim
            # deixa o comando valer em vez de falhar, e o aviso fica no log.
            print(AVISO_SEM_CONTROLE)
            conexao.execute(
                "INSERT INTO controle_agente (id, agente_ligado) VALUES (1, false) "
                "ON CONFLICT (id) DO NOTHING"
            )
            linha = _controle_travado(conexao)
        ligado, desde, ultimo_wamid = linha
        if ultimo_wamid == wamid:
            return None

        novo = {Comando.PARAR: False, Comando.LIGAR: True}.get(comando, ligado)
        mudou = novo != ligado
        pendentes: tuple[Pendente, ...] = ()
        # LIGAR com o agente já ligado também lista: quem chama separa as
        # paradas há mais de 5 min (controle.parados), que são falha.
        if comando in (Comando.STATUS, Comando.LIGAR):
            pendentes = tuple(conversas_sem_resposta(conexao))
        # No SET, agente_ligado é o valor antigo: só a troca de estado muda
        # atualizado_em e atualizado_por.
        ligado, desde = conexao.execute(
            """
            UPDATE controle_agente SET
                agente_ligado = %(novo)s,
                atualizado_em = CASE WHEN agente_ligado <> %(novo)s THEN now() ELSE atualizado_em END,
                atualizado_por = CASE WHEN agente_ligado <> %(novo)s THEN %(telefone)s ELSE atualizado_por END,
                ultimo_comando_wamid = %(wamid)s,
                retomada_da_manha = COALESCE(%(manha)s, retomada_da_manha)
            WHERE id = 1
            RETURNING agente_ligado, atualizado_em
            """,
            {
                "novo": novo,
                "telefone": telefone,
                "wamid": wamid,
                "manha": hoje if comando is Comando.LIGAR else None,
            },
        ).fetchone()
    return Controle(ligado=ligado, desde=desde, pendentes=pendentes, mudou=mudou)


def _controle_travado(conexao: psycopg.Connection):
    # FOR UPDATE: dois comandos ao mesmo tempo aplicam um depois do outro.
    return conexao.execute(
        "SELECT agente_ligado, atualizado_em, ultimo_comando_wamid "
        "FROM controle_agente WHERE id = 1 FOR UPDATE"
    ).fetchone()


class Manha(str, Enum):
    """Resultado de marcar_retomada_da_manha."""

    # Este evento marcou o dia: é ele que retoma.
    MARCADA = "marcada"
    # Outro evento (ou um LIGAR) já marcou hoje.
    JA_FEITA = "ja_feita"
    # Agente desligado: o dia não é marcado, e quem retoma é o LIGAR.
    DESLIGADO = "desligado"


def marcar_retomada_da_manha(conexao: psycopg.Connection, hoje: date) -> tuple[Manha, tuple[Pendente, ...]]:
    """Marca a retomada da manhã de hoje, se ninguém marcou; devolve as pendentes se foi esta.

    O UPDATE só passa uma vez por dia: um segundo evento ao mesmo tempo
    espera o primeiro terminar, vê o dia já marcado e não muda nada.
    """
    with conexao.transaction():
        marcada = conexao.execute(
            """
            UPDATE controle_agente SET retomada_da_manha = %(hoje)s
            WHERE id = 1 AND agente_ligado
              AND (retomada_da_manha IS NULL OR retomada_da_manha < %(hoje)s)
            RETURNING 1
            """,
            {"hoje": hoje},
        ).fetchone()
        if marcada:
            return Manha.MARCADA, tuple(conversas_sem_resposta(conexao))
        linha = conexao.execute("SELECT agente_ligado FROM controle_agente WHERE id = 1").fetchone()
    if linha is None or not linha[0]:
        return Manha.DESLIGADO, ()
    return Manha.JA_FEITA, ()


def conversas_sem_resposta(conexao: psycopg.Connection) -> list[Pendente]:
    """Conversas com o agente cuja última mensagem é do lead, as mais antigas primeiro.

    "Sem resposta" é olhar a conversa, e não o horário do desligamento: a
    resposta da corretora pelo app (eco) ou do agente tira a conversa da
    lista, e a do lead que escreveu antes do PARAR, mas cuja resposta não
    saiu, entra. Reação não conta como mensagem nem como resposta. Conversa
    já passada para a corretora fica de fora: ela recebeu o alerta.

    A boas-vindas de fora do horário também não é resposta: quem escreveu
    à noite continua na lista, "desde" a primeira mensagem dele depois da
    última resposta de verdade. boas_vindas diz se ele a recebeu.
    """
    linhas = conexao.execute(
        """
        WITH resposta AS (
            SELECT c.telefone,
                   -- O balão de uma resposta gravada responde até a mensagem
                   -- que a originou, mesmo que saia depois de outra do lead.
                   COALESCE(max(COALESCE(d.origem_id, m.id)) FILTER (
                       WHERE m.autor <> 'lead'
                         AND NOT (m.autor = 'agente' AND m.texto = %(boas_vindas)s)
                   ), 0) AS ultima
            FROM conversas AS c
            LEFT JOIN mensagens AS m ON m.telefone = c.telefone AND m.tipo <> %(reacao)s
            LEFT JOIN respostas AS d ON d.id = m.resposta_id
            WHERE c.estado = 'agente'
            GROUP BY c.telefone
        )
        SELECT r.telefone, l.nome, min(m.recebida_em), max(m.recebida_em),
               (array_agg(m.wamid ORDER BY m.id DESC))[1], count(*),
               EXISTS (
                   SELECT 1 FROM mensagens AS b
                   WHERE b.telefone = r.telefone AND b.id > r.ultima
                     AND b.autor = 'agente' AND b.texto = %(boas_vindas)s
               )
        FROM resposta AS r
        JOIN leads AS l ON l.telefone = r.telefone
        JOIN mensagens AS m ON m.telefone = r.telefone AND m.id > r.ultima
                           AND m.autor = 'lead' AND m.tipo <> %(reacao)s
        GROUP BY r.telefone, l.nome, r.ultima
        ORDER BY min(m.recebida_em), r.telefone
        """,
        {"reacao": TIPO_REACAO, "boas_vindas": BOAS_VINDAS},
    ).fetchall()
    return [Pendente(*linha) for linha in linhas]


def estado_da_conversa(conexao: psycopg.Connection, telefone: str) -> str | None:
    linha = conexao.execute(
        "SELECT estado FROM conversas WHERE telefone = %s", (telefone,)
    ).fetchone()
    return linha[0] if linha else None


# --- leitura e escrita do atendimento (app/atendimento.py) ------------------
#
# Funções que recebem a conexão, para os testes rodarem o SQL contra o
# PostgreSQL. O atendimento chama todas por executar(), que abre a conexão.


@dataclass(frozen=True)
class Registro:
    """Mensagem já gravada, como o agente a lê (ver agent.MensagemDaConversa)."""

    autor: str
    tipo: str
    texto: str | None
    wamid: str | None = None
    # Balão do agente: wamid da mensagem do lead que ele responde (tabela respostas).
    origem: str | None = None


@dataclass(frozen=True)
class Situacao:
    estado: str | None
    # wamid da mensagem do lead gravada por último (ordem de gravação, não de
    # sendTime): é com ele que o atendimento sabe se chegou mensagem mais nova.
    ultima_do_lead: str | None
    # Kill switch (ADR 0007). Sem a linha em controle_agente, False.
    agente_ligado: bool
    # Já há resposta de verdade (do agente, sem contar a boas-vindas, ou da
    # corretora) depois da última mensagem do lead. Só a retomada olha: duas
    # retomadas da mesma conversa (LIGAR e a da manhã) não respondem duas vezes.
    respondida: bool = False


def executar(funcao, *args):
    """Abre uma conexão, roda funcao(conexao, *args) e fecha."""
    with conectar() as conexao:
        return funcao(conexao, *args)


def situacao(conexao: psycopg.Connection, telefone: str) -> Situacao:
    linha = conexao.execute(
        """
        SELECT
            (SELECT estado FROM conversas WHERE telefone = %(telefone)s),
            (SELECT wamid FROM mensagens
             WHERE telefone = %(telefone)s AND autor = 'lead' AND tipo <> %(reacao)s
             ORDER BY id DESC LIMIT 1),
            (SELECT agente_ligado FROM controle_agente WHERE id = 1),
            EXISTS (
                SELECT 1 FROM mensagens AS r
                LEFT JOIN respostas AS d ON d.id = r.resposta_id
                WHERE r.telefone = %(telefone)s AND r.autor <> 'lead' AND r.tipo <> %(reacao)s
                  AND NOT (r.autor = 'agente' AND r.texto = %(boas_vindas)s)
                  AND COALESCE(d.origem_id, r.id) >= COALESCE((
                      SELECT max(id) FROM mensagens
                      WHERE telefone = %(telefone)s AND autor = 'lead' AND tipo <> %(reacao)s
                  ), 0)
            )
        """,
        {"telefone": telefone, "reacao": TIPO_REACAO, "boas_vindas": BOAS_VINDAS},
    ).fetchone()
    ligado = linha[2]
    if ligado is None:
        # Desligado na dúvida: um banco sem a linha (schema antigo no Neon)
        # não pode deixar o agente falar sem kill switch.
        print(AVISO_SEM_CONTROLE)
    return Situacao(estado=linha[0], ultima_do_lead=linha[1], agente_ligado=bool(ligado), respondida=linha[3])


def ultimas_mensagens(conexao: psycopg.Connection, telefone: str, limite: int) -> list[Registro]:
    """As últimas `limite` mensagens da conversa, da mais antiga para a mais nova (sem reações)."""
    linhas = conexao.execute(
        """
        SELECT r.autor, r.tipo, r.texto, r.wamid, o.wamid FROM (
            SELECT id, autor, tipo, texto, wamid, resposta_id FROM mensagens
            WHERE telefone = %s AND tipo <> %s ORDER BY id DESC LIMIT %s
        ) AS r
        LEFT JOIN respostas AS d ON d.id = r.resposta_id
        LEFT JOIN mensagens AS o ON o.id = d.origem_id
        ORDER BY r.id
        """,
        (telefone, TIPO_REACAO, limite),
    ).fetchall()
    return [Registro(*linha) for linha in linhas]


def passar_para_corretora(
    conexao: psycopg.Connection,
    telefone: str,
    motivo: str,
    detalhe: dict | None = None,
) -> bool:
    """Passa a conversa para a corretora e grava o motivo; True se ela estava com o agente.

    Mesmo efeito do eco: o agente fica em silêncio nessa conversa até ser
    reativado. O WHERE mantém atualizado_em e o motivo da primeira passagem,
    e o False diz a quem chama que a corretora já tinha assumido: aí não sai
    mensagem-ponte nem alerta de novo.
    """
    cursor = conexao.execute(
        """
        UPDATE conversas
        SET estado = 'corretora', atualizado_em = now(),
            motivo_passagem = %s, detalhe_passagem = %s
        WHERE telefone = %s AND estado <> 'corretora'
        """,
        (motivo, Jsonb(detalhe) if detalhe is not None else None, telefone),
    )
    return cursor.rowcount > 0


# Campos da ficha que registrar_lead pode preencher (app/ferramentas.py). Lista
# fechada: o nome da coluna vai no SQL, então nada fora dela passa.
CAMPOS_DO_LEAD = (
    "estagio",
    "composicao_renda",
    "vinculo",
    "vinculo_outra_pessoa",
    "renda_bruta",
    "regiao_atual",
    "regiao_interesse",
    "contato_anterior",
    "motivo_contato_anterior",
)
STATUS_DO_LEAD = ("ativo", "escalado", "nutricao")


def atualizar_lead(
    conexao: psycopg.Connection,
    telefone: str,
    campos: dict | None = None,
    status: str | None = None,
    motivo_nutricao: str | None = None,
) -> list[str]:
    """Grava na ficha do lead só o que veio; o resto fica como está. Devolve os nomes gravados.

    Upsert pelo telefone, que vem do atendimento e nunca da IA. status e
    motivo_nutricao são do código (passagem), não de registrar_lead.
    """
    valores = {nome: valor for nome, valor in (campos or {}).items() if valor is not None}
    desconhecidos = set(valores) - set(CAMPOS_DO_LEAD)
    if desconhecidos:
        # Só a contagem: o nome poderia ser texto que a IA inventou.
        raise ValueError(f"{len(desconhecidos)} campo(s) fora da ficha do lead")
    if status is not None:
        if status not in STATUS_DO_LEAD:
            raise ValueError(f"status deve ser um de: {', '.join(STATUS_DO_LEAD)}")
        valores["status"] = status
        # Junto com o status, sempre: um lead que sai da nutrição não leva o motivo antigo.
        valores["motivo_nutricao"] = motivo_nutricao
    if not valores:
        return []
    colunas = [sql.Identifier(nome) for nome in valores]
    conexao.execute(
        sql.SQL(
            "INSERT INTO leads (telefone, {colunas}) VALUES (%s, {marcas}) "
            "ON CONFLICT (telefone) DO UPDATE SET {trocas}"
        ).format(
            colunas=sql.SQL(", ").join(colunas),
            marcas=sql.SQL(", ").join(sql.Placeholder() * len(colunas)),
            trocas=sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(c) for c in colunas),
        ),
        (telefone, *valores.values()),
    )
    return list(valores)


def registrar_turno(
    conexao: psycopg.Connection,
    telefone: str,
    consumo,
    resultado: str,
    custo: float | None,
    mensagem_wamid: str | None = None,
) -> None:
    """Grava a linha do turno (app/metricas.py): só números, nomes de ferramentas e o resultado."""
    conexao.execute(
        """
        INSERT INTO turnos (telefone, modelo, chamadas_ia, tokens_entrada, tokens_saida,
                            latencia_ms, ferramentas, resultado, custo_estimado, mensagem_wamid)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            telefone,
            consumo.modelo,
            consumo.chamadas,
            consumo.tokens_entrada,
            consumo.tokens_saida,
            consumo.latencia_ms,
            list(consumo.ferramentas),
            resultado,
            custo,
            mensagem_wamid,
        ),
    )


def nome_do_lead(conexao: psycopg.Connection, telefone: str) -> str | None:
    """Nome do perfil do WhatsApp do lead, se ele tiver."""
    linha = conexao.execute("SELECT nome FROM leads WHERE telefone = %s", (telefone,)).fetchone()
    return linha[0] if linha else None


def contato_anterior_do_lead(conexao: psycopg.Connection, telefone: str) -> tuple[bool | None, str | None]:
    """Se o lead já teve contato antes e o motivo que ele contou, para o alerta."""
    linha = conexao.execute(
        "SELECT contato_anterior, motivo_contato_anterior FROM leads WHERE telefone = %s", (telefone,)
    ).fetchone()
    return (linha[0], linha[1]) if linha else (None, None)


def registrar_envio(
    conexao: psycopg.Connection,
    telefone: str,
    wamid: str,
    texto: str,
    resposta_id: int | None = None,
    posicao: int = 0,
) -> None:
    """Grava um balão que o agente enviou, com o wamid que a YCloud devolveu.

    Com o wamid gravado, um eco ou reenvio dessa mesma mensagem cai no ON
    CONFLICT e não muda o estado da conversa.

    resposta_id e posicao: marca o balão como enviado na resposta, na mesma
    transação, para a retomada nunca ver um sem o outro. O primeiro balão
    também faz valer o andamento gravado com a resposta.
    """
    with conexao.transaction():
        conexao.execute(
            """
            INSERT INTO mensagens (wamid, telefone, autor, tipo, texto, resposta_id)
            VALUES (%s, %s, 'agente', 'text', %s, %s)
            ON CONFLICT (wamid) DO NOTHING
            """,
            (wamid, telefone, texto, resposta_id),
        )
        if resposta_id is not None:
            conexao.execute(
                "UPDATE respostas SET enviados = GREATEST(enviados, %s), atualizada_em = now() WHERE id = %s",
                (posicao + 1, resposta_id),
            )
            if posicao == 0:
                _aplicar_andamento(conexao, resposta_id)


def agente_enviou_desde(
    conexao: psycopg.Connection, telefone: str, texto: str, desde: datetime
) -> bool:
    """True se o agente já mandou exatamente esse texto a esse número desde `desde`."""
    linha = conexao.execute(
        """
        SELECT 1 FROM mensagens
        WHERE telefone = %s AND autor = 'agente' AND texto = %s AND recebida_em >= %s
        LIMIT 1
        """,
        (telefone, texto, desde),
    ).fetchone()
    return linha is not None


# --- respostas gravadas antes do envio (ADR 0009) ----------------------------

RESPOSTA = "resposta"
ABERTURA = "abertura"
PASSAGEM = "passagem"
BOAS_VINDAS_DA_NOITE = "boas_vindas"

CONCLUIDA = "concluida"
CANCELADA = "cancelada"


@dataclass(frozen=True)
class Resposta:
    """Resposta aberta: o que falta mandar é baloes[enviados:]."""

    id: int
    telefone: str
    tipo: str
    baloes: tuple[str, ...]
    enviados: int = 0
    motivo: str | None = None
    detalhe: dict | None = None
    alerta_enviado: bool = False
    # Quantas vezes foi reservada. Só quem tem o número atual manda ou fecha.
    retomadas: int = 0


@dataclass(frozen=True)
class RespostaAberta:
    """Resposta aberta, com o que as travas da retomada olham."""

    resposta: Resposta
    estado: str
    agente_ligado: bool
    # O lead escreveu depois da mensagem que originou a resposta.
    mensagem_mais_nova: bool
    # Última mensagem do lead: dela contam as 23 h da janela do WhatsApp.
    ultima_do_lead_em: datetime
    # A corretora escreveu pelo app depois da mensagem de origem.
    corretora_falou: bool
    # Segundos desde o último progresso.
    parada_ha: float


@dataclass(frozen=True)
class SemProcessamento:
    """Última mensagem do lead que nenhum processo chegou a responder."""

    wamid: str
    telefone: str
    recebida_em: datetime
    gravada_em: datetime


_COLUNAS_DA_RESPOSTA = (
    "d.id, d.telefone, d.tipo, d.baloes, d.enviados, d.motivo, d.detalhe, d.alerta_enviado, d.retomadas"
)


def _resposta(linha) -> Resposta:
    id_, telefone, tipo, baloes, *resto = linha
    return Resposta(id_, telefone, tipo, tuple(baloes), *resto)


def abrir_resposta(
    conexao: psycopg.Connection,
    telefone: str,
    origem_wamid: str,
    tipo: str,
    baloes: list[str],
    motivo: str | None = None,
    detalhe: dict | None = None,
    andamento: Andamento | None = None,
) -> Resposta | None:
    """Grava a resposta inteira antes do primeiro balão; None se não é para mandar.

    None: outro processo já respondeu a esta mensagem ou, na passagem, a
    corretora já tinha assumido. Na passagem, a conversa muda de mãos na mesma
    transação: morrer entre uma coisa e outra deixaria o lead sem ponte e a
    corretora sem alerta.

    andamento: como a conversa fica depois desta resposta. Vale quando o
    primeiro balão sair (registrar_envio); na passagem, já aqui, porque ela
    acontece mesmo que a ponte não saia.
    """
    with conexao.transaction() as transacao:
        linha = conexao.execute(
            """
            INSERT INTO respostas (telefone, origem_id, tipo, baloes, motivo, detalhe, andamento)
            SELECT %s, id, %s, %s, %s, %s, %s FROM mensagens WHERE wamid = %s
            ON CONFLICT DO NOTHING
            RETURNING id
            """,
            (
                telefone,
                tipo,
                list(baloes),
                motivo,
                Jsonb(detalhe) if detalhe is not None else None,
                Jsonb(andamento_modulo.para_json(andamento)) if andamento is not None else None,
                origem_wamid,
            ),
        ).fetchone()
        if linha is None:
            return None
        if tipo == PASSAGEM and not passar_para_corretora(conexao, telefone, motivo, detalhe):
            raise psycopg.Rollback(transacao)
        if tipo == PASSAGEM:
            _aplicar_andamento(conexao, linha[0])
        return Resposta(linha[0], telefone, tipo, tuple(baloes), motivo=motivo, detalhe=detalhe)
    return None


def ler_andamento(conexao: psycopg.Connection, telefone: str) -> Andamento:
    """O andamento da conversa; sem linha, o do começo."""
    colunas = sql.SQL(", ").join(map(sql.Identifier, andamento_modulo.CAMPOS))
    linha = conexao.execute(
        sql.SQL("SELECT {} FROM andamentos WHERE telefone = %s").format(colunas), (telefone,)
    ).fetchone()
    return andamento_modulo.de_json(dict(zip(andamento_modulo.CAMPOS, linha))) if linha else Andamento()


def _aplicar_andamento(conexao: psycopg.Connection, resposta_id: int) -> None:
    """O andamento gravado com a resposta passa a ser o da conversa; sem ele, nada muda."""
    telefone, dados = conexao.execute(
        "SELECT telefone, andamento FROM respostas WHERE id = %s", (resposta_id,)
    ).fetchone()
    if dados is None:
        return
    novo = andamento_modulo.de_json(dados)
    valores = [list(v) if isinstance(v, tuple) else v for v in (getattr(novo, c) for c in andamento_modulo.CAMPOS)]
    colunas = [sql.Identifier(nome) for nome in andamento_modulo.CAMPOS]
    conexao.execute(
        sql.SQL(
            "INSERT INTO andamentos (telefone, {colunas}) VALUES (%s, {marcas}) "
            "ON CONFLICT (telefone) DO UPDATE SET {trocas}, atualizado_em = now()"
        ).format(
            colunas=sql.SQL(", ").join(colunas),
            marcas=sql.SQL(", ").join(sql.Placeholder() * len(colunas)),
            trocas=sql.SQL(", ").join(sql.SQL("{0} = EXCLUDED.{0}").format(c) for c in colunas),
        ),
        (telefone, *valores),
    )


def renovar_resposta(conexao: psycopg.Connection, resposta_id: int, retomadas: int) -> bool | None:
    """Antes de cada balão: marca progresso e diz se o agente está ligado.

    None quando a resposta não é mais deste processo (outro a reservou ou ela
    já foi fechada): aí ele não manda mais nada.
    """
    linha = conexao.execute(
        """
        UPDATE respostas SET atualizada_em = now()
        WHERE id = %s AND retomadas = %s AND situacao = 'aberta'
        RETURNING COALESCE((SELECT agente_ligado FROM controle_agente WHERE id = 1), false)
        """,
        (resposta_id, retomadas),
    ).fetchone()
    return linha[0] if linha else None


def marcar_alerta(conexao: psycopg.Connection, resposta_id: int) -> None:
    conexao.execute(
        "UPDATE respostas SET alerta_enviado = true, atualizada_em = now() WHERE id = %s", (resposta_id,)
    )


def fechar_resposta(conexao: psycopg.Connection, resposta_id: int, retomadas: int, situacao_final: str) -> bool:
    cursor = conexao.execute(
        """
        UPDATE respostas SET situacao = %s, atualizada_em = now()
        WHERE id = %s AND retomadas = %s AND situacao = 'aberta'
        """,
        (situacao_final, resposta_id, retomadas),
    )
    return cursor.rowcount > 0


def reservar_resposta(conexao: psycopg.Connection, resposta_id: int, retomadas: int, segundos: int) -> bool:
    """Reserva atômica: de dois processos ao mesmo tempo, só um recebe True.

    O UPDATE do segundo espera o do primeiro, vê retomadas já trocado e não
    muda nada. Quem reserva passa a usar retomadas + 1.
    """
    cursor = conexao.execute(
        """
        UPDATE respostas SET retomadas = retomadas + 1, atualizada_em = now()
        WHERE id = %s AND retomadas = %s AND situacao = 'aberta'
          AND atualizada_em < now() - make_interval(secs => %s)
        """,
        (resposta_id, retomadas, segundos),
    )
    return cursor.rowcount > 0


def respostas_abertas(conexao: psycopg.Connection) -> list[RespostaAberta]:
    """Todas as respostas abertas, também as que ainda estão andando, as mais antigas primeiro."""
    linhas = conexao.execute(
        f"""
        SELECT {_COLUNAS_DA_RESPOSTA},
               c.estado,
               COALESCE((SELECT agente_ligado FROM controle_agente WHERE id = 1), false),
               u.id > d.origem_id,
               u.recebida_em,
               EXISTS (
                   SELECT 1 FROM mensagens AS e
                   WHERE e.telefone = d.telefone AND e.autor = 'corretora' AND e.id > d.origem_id
               ),
               EXTRACT(EPOCH FROM now() - d.atualizada_em)::float
        FROM respostas AS d
        JOIN conversas AS c ON c.telefone = d.telefone
        CROSS JOIN LATERAL (
            SELECT m.id, m.recebida_em FROM mensagens AS m
            WHERE m.telefone = d.telefone AND m.autor = 'lead' AND m.tipo <> %s
            ORDER BY m.id DESC LIMIT 1
        ) AS u
        WHERE d.situacao = 'aberta'
        ORDER BY d.id
        """,
        (TIPO_REACAO,),
    ).fetchall()
    return [RespostaAberta(_resposta(linha[:9]), *linha[9:]) for linha in linhas]


def abertura_aberta(conexao: psycopg.Connection, telefone: str, wamid: str) -> tuple[Resposta, float] | None:
    """Abertura ainda não fechada que responde a outra mensagem que não `wamid`, e há quantos segundos parou."""
    linha = conexao.execute(
        f"""
        SELECT {_COLUNAS_DA_RESPOSTA}, EXTRACT(EPOCH FROM now() - d.atualizada_em)::float
        FROM respostas AS d
        JOIN mensagens AS o ON o.id = d.origem_id
        WHERE d.telefone = %s AND d.tipo = 'abertura' AND d.situacao = 'aberta' AND o.wamid <> %s
        ORDER BY d.id DESC LIMIT 1
        """,
        (telefone, wamid),
    ).fetchone()
    return (_resposta(linha[:9]), linha[9]) if linha else None


def mensagens_sem_processamento(conexao: psycopg.Connection, minutos: int, horas: int) -> list[SemProcessamento]:
    """Última mensagem do lead que ficou sem resposta e sem rastro de que alguém tentou.

    Rastro: turno registrado (falha do provedor também registra) ou resposta
    gravada, de qualquer tipo. Turno sem mensagem_wamid é de antes da coluna:
    vale se veio depois da mensagem. Ficam de fora as reprocessadas e as
    gravadas antes de o agente ser ligado, que são do LIGAR AGENTE.
    """
    linhas = conexao.execute(
        """
        SELECT u.wamid, u.telefone, u.recebida_em, u.gravada_em
        FROM conversas AS c
        JOIN controle_agente AS k ON k.id = 1 AND k.agente_ligado
        CROSS JOIN LATERAL (
            SELECT m.* FROM mensagens AS m
            WHERE m.telefone = c.telefone AND m.autor = 'lead' AND m.tipo <> %(reacao)s
            ORDER BY m.id DESC LIMIT 1
        ) AS u
        WHERE c.estado = 'agente'
          AND u.reprocessada_em IS NULL
          AND u.gravada_em < now() - make_interval(mins => %(minutos)s)
          AND u.gravada_em > k.atualizado_em
          AND u.recebida_em > now() - make_interval(hours => %(horas)s)
          AND NOT EXISTS (
              SELECT 1 FROM turnos AS t
              WHERE t.telefone = u.telefone
                AND (t.mensagem_wamid = u.wamid
                     OR (t.mensagem_wamid IS NULL AND t.criado_em >= u.recebida_em))
          )
          AND NOT EXISTS (
              SELECT 1 FROM respostas AS d WHERE d.origem_id = u.id AND d.situacao <> 'cancelada'
          )
          AND NOT EXISTS (
              SELECT 1 FROM mensagens AS r
              LEFT JOIN respostas AS d ON d.id = r.resposta_id
              WHERE r.telefone = u.telefone AND r.autor <> 'lead' AND r.tipo <> %(reacao)s
                AND COALESCE(d.origem_id, r.id) >= u.id
          )
        ORDER BY u.id
        """,
        {"reacao": TIPO_REACAO, "minutos": minutos, "horas": horas},
    ).fetchall()
    return [SemProcessamento(*linha) for linha in linhas]


def reservar_mensagem(conexao: psycopg.Connection, wamid: str) -> bool:
    """Marca a mensagem como reprocessada; True só para o primeiro, e uma vez na vida dela."""
    cursor = conexao.execute(
        "UPDATE mensagens SET reprocessada_em = now() WHERE wamid = %s AND reprocessada_em IS NULL", (wamid,)
    )
    return cursor.rowcount > 0
