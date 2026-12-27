-- Schema do agente. Aplicado por: python -m scripts.criar_tabelas
--
-- Tudo usa IF NOT EXISTS para o script poder rodar de novo sem erro
-- (no Neon, no PostgreSQL de teste e no CI).

-- Um lead por número de WhatsApp.
CREATE TABLE IF NOT EXISTS leads (
    -- Número como a YCloud manda, em E.164 com "+" (ex.: +5511999998888).
    -- Não normalizamos: a mensagem do lead (campo "from") e o eco da corretora
    -- (campo "to") chegam no mesmo formato, e mexer nele por conta própria
    -- poderia separar a mesma pessoa em dois leads.
    telefone       TEXT PRIMARY KEY,
    nome           TEXT,           -- nome do perfil do WhatsApp; pode faltar
    -- Objeto "referral" da YCloud guardado como veio (anúncio de clique para
    -- WhatsApp). JSONB porque os campos são da Meta e podem mudar; assim não
    -- perdemos nada e dá para consultar depois (origem_anuncio->>'source_id').
    origem_anuncio JSONB,
    -- Quem indicou o lead. Ainda não é preenchido pelo webhook: o formato
    -- (telefone ou nome de quem indicou) será definido quando a indicação
    -- entrar no fluxo.
    indicado_por   TEXT,
    criado_em      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Ficha do lead, preenchida pela ferramenta registrar_lead (app/ferramentas.py).
-- Tudo opcional: cada turno grava só o que o lead contou. As listas fechadas
-- são as mesmas de ferramentas.py. Sem coluna para CPF, RG ou documento.
-- ADD COLUMN IF NOT EXISTS: o banco do Neon já tem a tabela sem elas.
ALTER TABLE leads ADD COLUMN IF NOT EXISTS estagio TEXT
    CHECK (estagio IN ('primeiro_contato', 'ja_visitou', 'ja_fez_analise'));
ALTER TABLE leads ADD COLUMN IF NOT EXISTS composicao_renda TEXT
    CHECK (composicao_renda IN ('individual', 'composta'));
ALTER TABLE leads ADD COLUMN IF NOT EXISTS vinculo TEXT
    CHECK (vinculo IN ('clt', 'autonomo', 'informal', 'aposentado', 'servidor_publico'));
-- Renda bruta mensal em reais.
ALTER TABLE leads ADD COLUMN IF NOT EXISTS renda_bruta NUMERIC(10, 2)
    CHECK (renda_bruta > 0 AND renda_bruta <= 100000);
ALTER TABLE leads ADD COLUMN IF NOT EXISTS regiao_atual TEXT;
ALTER TABLE leads ADD COLUMN IF NOT EXISTS regiao_interesse TEXT;
-- Já visitou, fez análise ou conversou com algum corretor antes (resposta à
-- pergunta 1). O motivo só se o lead contou, curto e nas palavras dele, sem CPF.
-- Vai em todo alerta de passagem.
ALTER TABLE leads ADD COLUMN IF NOT EXISTS contato_anterior BOOLEAN;
ALTER TABLE leads ADD COLUMN IF NOT EXISTS motivo_contato_anterior TEXT;
-- Decididos pelo código, nunca pela IA: toda passagem vira escalado, e nome
-- sujo (name_restriction) vira nutricao com motivo restricao_nome.
ALTER TABLE leads ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'ativo'
    CHECK (status IN ('ativo', 'escalado', 'nutricao'));
ALTER TABLE leads ADD COLUMN IF NOT EXISTS motivo_nutricao TEXT;

-- Toda mensagem da conversa: do lead, da corretora (pelo app) e do agente.
CREATE TABLE IF NOT EXISTS mensagens (
    -- Chave própria para ordenar e referenciar; o wamid é só a chave de
    -- deduplicação (a YCloud reenvia o mesmo evento quando não recebe 2xx).
    id          BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    wamid       TEXT NOT NULL UNIQUE,
    telefone    TEXT NOT NULL REFERENCES leads (telefone),
    autor       TEXT NOT NULL CHECK (autor IN ('lead', 'corretora', 'agente')),
    tipo        TEXT NOT NULL,     -- text, image, audio, document...
    texto       TEXT,              -- corpo do texto ou legenda da mídia
    recebida_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- O agente vai ler o histórico de um lead em ordem; este índice cobre isso.
CREATE INDEX IF NOT EXISTS mensagens_telefone_recebida_em
    ON mensagens (telefone, recebida_em);

-- Quem está falando com o lead agora. Regra do documento 04: depois que a
-- corretora assume, o agente fica em silêncio até ser reativado.
CREATE TABLE IF NOT EXISTS conversas (
    telefone      TEXT PRIMARY KEY REFERENCES leads (telefone),
    estado        TEXT NOT NULL CHECK (estado IN ('agente', 'corretora')),
    atualizado_em TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Por que o agente passou a conversa para a corretora (ADR 0005). Ficam
-- vazias quando quem assumiu foi ela mesma, pelo app (eco).
-- motivo_passagem: valor de HandoffReason (app/guardrails.py), ex.: special_case.
-- detalhe_passagem: o que acompanha o motivo; na visita, {"dia", "horario", "local"}.
-- ADD COLUMN IF NOT EXISTS: o banco do Neon já tem a tabela sem elas.
ALTER TABLE conversas ADD COLUMN IF NOT EXISTS motivo_passagem TEXT;
ALTER TABLE conversas ADD COLUMN IF NOT EXISTS detalhe_passagem JSONB;

-- Kill switch (ADR 0007): uma linha só, id fixo em 1. Desligado, o agente
-- continua gravando as mensagens, mas não manda nada a ninguém. Muda pelos
-- comandos PARAR AGENTE e LIGAR AGENTE, mandados por WhatsApp.
CREATE TABLE IF NOT EXISTS controle_agente (
    id                   INTEGER PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    agente_ligado        BOOLEAN NOT NULL,
    -- Quando o estado mudou por último (o "desde" do STATUS AGENTE).
    atualizado_em        TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- Quem mudou, em E.164. Fica só aqui: no log vai o número mascarado.
    atualizado_por       TEXT,
    -- wamid do último comando aplicado: reenvio da YCloud não aplica de novo.
    ultimo_comando_wamid TEXT
);

-- Dia (São Paulo) da última retomada da manhã (ADR 0007): no primeiro evento
-- depois das 6h, o agente responde quem escreveu à noite, uma vez por dia. Um
-- UPDATE que só passa se o dia ainda não foi marcado impede que dois eventos
-- simultâneos retomem duas vezes. LIGAR AGENTE no horário também marca.
ALTER TABLE controle_agente ADD COLUMN IF NOT EXISTS retomada_da_manha DATE;

-- Ligado na criação. ON CONFLICT DO NOTHING: rodar o script de novo nunca
-- religa um agente que a corretora desligou. Sem esta linha, o agente conta
-- como desligado (app/repositorio.py).
INSERT INTO controle_agente (id, agente_ligado) VALUES (1, true)
ON CONFLICT (id) DO NOTHING;

-- Uma linha por turno do atendimento (app/metricas.py): cada vez que o agente
-- chega à IA ou passa a conversa na entrada. Nenhum texto de mensagem.
-- chamadas_ia e os tokens somam todas as chamadas do turno, inclusive a
-- recusada por limite; latencia_ms é a soma das chamadas à IA.
-- custo_estimado: tokens vezes LLM_PRICE_*_PER_MILLION da hora do turno;
-- nulo sem as variáveis.
-- descartado: a IA respondeu, mas nada saiu (mensagem mais nova, corretora
-- assumiu ou agente desligado).
CREATE TABLE IF NOT EXISTS turnos (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    telefone       TEXT NOT NULL REFERENCES leads (telefone),
    criado_em      TIMESTAMPTZ NOT NULL DEFAULT now(),
    modelo         TEXT,
    chamadas_ia    INTEGER NOT NULL DEFAULT 0,
    tokens_entrada INTEGER NOT NULL DEFAULT 0,
    tokens_saida   INTEGER NOT NULL DEFAULT 0,
    latencia_ms    INTEGER NOT NULL DEFAULT 0,
    ferramentas    TEXT[] NOT NULL DEFAULT '{}',
    resultado      TEXT NOT NULL
        CHECK (resultado IN ('respondeu', 'passou', 'limite_do_provedor', 'erro', 'descartado')),
    custo_estimado NUMERIC(12, 6)
);

CREATE INDEX IF NOT EXISTS turnos_telefone_criado_em ON turnos (telefone, criado_em);

-- Resposta do agente, inteira, gravada antes do primeiro balão (ADR 0009): se
-- o processo morrer no meio (deploy, reinício), outro manda só o que falta.
-- origem_id: a mensagem do lead que ela responde.
-- enviados: quantos balões já saíram, na ordem de baloes.
-- motivo, detalhe e alerta_enviado: só na passagem para a corretora.
-- atualizada_em: último progresso; parada há mais de 60 s, pode ser retomada.
-- retomadas: sobe a cada reserva e serve de senha: o processo que perdeu a
-- reserva não manda mais nada.
CREATE TABLE IF NOT EXISTS respostas (
    id             BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    telefone       TEXT NOT NULL REFERENCES leads (telefone),
    origem_id      BIGINT NOT NULL REFERENCES mensagens (id),
    tipo           TEXT NOT NULL CHECK (tipo IN ('resposta', 'abertura', 'passagem', 'boas_vindas')),
    baloes         TEXT[] NOT NULL,
    enviados       INTEGER NOT NULL DEFAULT 0,
    motivo         TEXT,
    detalhe        JSONB,
    alerta_enviado BOOLEAN NOT NULL DEFAULT false,
    situacao       TEXT NOT NULL DEFAULT 'aberta'
        CHECK (situacao IN ('aberta', 'concluida', 'cancelada')),
    retomadas      INTEGER NOT NULL DEFAULT 0,
    criada_em      TIMESTAMPTZ NOT NULL DEFAULT now(),
    atualizada_em  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Uma resposta só para cada mensagem do lead, mesmo com dois processos ao
-- mesmo tempo. A boas-vindas da noite conta à parte: de manhã a mesma mensagem
-- recebe a resposta de verdade. Cancelada libera a mensagem (LIGAR AGENTE).
CREATE UNIQUE INDEX IF NOT EXISTS respostas_uma_por_mensagem
    ON respostas (origem_id, (tipo = 'boas_vindas')) WHERE situacao <> 'cancelada';
CREATE INDEX IF NOT EXISTS respostas_abertas ON respostas (atualizada_em) WHERE situacao = 'aberta';

-- De que resposta é o balão: um que sai depois de o lead escrever de novo
-- responde à mensagem antiga, e não à nova.
ALTER TABLE mensagens ADD COLUMN IF NOT EXISTS resposta_id BIGINT REFERENCES respostas (id);
-- Quando a linha foi gravada (recebida_em é a hora do WhatsApp, que pode
-- chegar atrasada) e quando ela foi reprocessada, uma vez só, porque o
-- processo morreu antes de responder.
ALTER TABLE mensagens ADD COLUMN IF NOT EXISTS gravada_em TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE mensagens ADD COLUMN IF NOT EXISTS reprocessada_em TIMESTAMPTZ;
-- A mensagem do lead que o turno atendeu.
ALTER TABLE turnos ADD COLUMN IF NOT EXISTS mensagem_wamid TEXT;

-- Em que ponto a conversa está (app/andamento.py explica cada campo): o código
-- grava o que perguntou e ofereceu, em vez de reler o texto das mensagens.
CREATE TABLE IF NOT EXISTS andamentos (
    telefone            TEXT PRIMARY KEY REFERENCES leads (telefone),
    etapa               TEXT NOT NULL DEFAULT 'inicio'
        CONSTRAINT andamentos_etapa_check CHECK (etapa IN (
            'inicio', 'abertura', 'contato', 'renda', 'vinculo', 'caminho', 'documentos',
            'v_periodo', 'v_horario', 'v_plantao', 'v_preferencia', 'encerrada')),
    etapa_anterior      TEXT,
    explicacao_enviada  BOOLEAN NOT NULL DEFAULT false,
    quer                TEXT CHECK (quer IN ('analise', 'visita')),
    periodo             TEXT CHECK (periodo IN ('manha', 'tarde', 'noite')),
    dia                 DATE,
    dia_pedido          BOOLEAN NOT NULL DEFAULT false,
    horarios_oferecidos TEXT[] NOT NULL DEFAULT '{}',
    horario             TEXT,
    plantoes_oferecidos TEXT[] NOT NULL DEFAULT '{}',
    plantao             TEXT,
    plantoes_recusados  TEXT[] NOT NULL DEFAULT '{}',
    preferencia         TEXT,
    recusou_analise     BOOLEAN NOT NULL DEFAULT false,
    recusou_visita      BOOLEAN NOT NULL DEFAULT false,
    convidou_visita     BOOLEAN NOT NULL DEFAULT false,
    perguntas_valor     INTEGER NOT NULL DEFAULT 0,
    audios              INTEGER NOT NULL DEFAULT 0,
    sem_avanco          INTEGER NOT NULL DEFAULT 0,
    adiamentos          INTEGER NOT NULL DEFAULT 0,
    desistencias        INTEGER NOT NULL DEFAULT 0,
    perguntas_abertas   TEXT[] NOT NULL DEFAULT '{}',
    duvidas             TEXT[] NOT NULL DEFAULT '{}',
    atualizado_em       TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- O andamento que passa a valer quando o primeiro balão desta resposta sair.
ALTER TABLE respostas ADD COLUMN IF NOT EXISTS andamento JSONB;
-- Como trabalha quem compra junto com o lead.
ALTER TABLE leads ADD COLUMN IF NOT EXISTS vinculo_outra_pessoa TEXT
    CHECK (vinculo_outra_pessoa IN ('clt', 'autonomo', 'informal', 'aposentado', 'servidor_publico'));
-- Só os nomes dos sinais lidos no turno, nunca o texto do lead.
ALTER TABLE turnos ADD COLUMN IF NOT EXISTS sinais TEXT[] NOT NULL DEFAULT '{}';
-- Desde quando a mensagem espera a IA voltar: ela é tentada de novo por 10
-- min e só então a conversa passa. Nulo: não espera.
ALTER TABLE mensagens ADD COLUMN IF NOT EXISTS ia_pendente_desde TIMESTAMPTZ;
-- Link temporário da YCloud para baixar o áudio do lead. Só existe até o áudio
-- virar texto, ou até o agente desistir dele; aí volta a ser nulo. O áudio em si
-- nunca é gravado.
ALTER TABLE mensagens ADD COLUMN IF NOT EXISTS audio_link TEXT;

-- Segundos entre inicio e fim contando só das 6h às 21h de São Paulo, o
-- horário em que o agente responde (app/guardrails.py). Todo dia da semana.
-- STRICT: sem fim (conversa ainda sem resposta), nulo, e não zero.
CREATE OR REPLACE FUNCTION segundos_no_horario(inicio TIMESTAMPTZ, fim TIMESTAMPTZ)
RETURNS NUMERIC LANGUAGE sql STABLE STRICT AS $$
    SELECT COALESCE(sum(GREATEST(0, EXTRACT(EPOCH FROM
               LEAST(fim, (dia::date + TIME '21:00') AT TIME ZONE 'America/Sao_Paulo')
             - GREATEST(inicio, (dia::date + TIME '06:00') AT TIME ZONE 'America/Sao_Paulo')))), 0)
    FROM generate_series(
        (inicio AT TIME ZONE 'America/Sao_Paulo')::date::timestamp,
        (fim AT TIME ZONE 'America/Sao_Paulo')::date::timestamp,
        INTERVAL '1 day'
    ) AS dia
$$;

-- Métricas por conversa. 1ª resposta: a primeira mensagem do agente ou da
-- corretora depois da primeira do lead. Do agente, só a enviada das 6h às
-- 21h: fora disso ele só manda a boas-vindas automática, que não é resposta.
-- O tempo até ela conta só os segundos dentro do horário.
CREATE OR REPLACE VIEW metricas_conversas AS
SELECT
    c.telefone,
    c.estado,
    c.motivo_passagem,
    count(t.id)                                             AS turnos,
    COALESCE(sum(t.chamadas_ia), 0)                         AS chamadas_ia,
    COALESCE(sum(t.tokens_entrada), 0)                      AS tokens_entrada,
    COALESCE(sum(t.tokens_saida), 0)                        AS tokens_saida,
    sum(t.custo_estimado)                                   AS custo_estimado,
    round(avg(t.latencia_ms) FILTER (WHERE t.chamadas_ia > 0)) AS latencia_media_ms,
    p.primeira_do_lead,
    r.primeira_resposta,
    round(segundos_no_horario(p.primeira_do_lead, r.primeira_resposta)) AS segundos_ate_primeira_resposta
FROM conversas AS c
CROSS JOIN LATERAL (
    SELECT min(m.recebida_em) AS primeira_do_lead
    FROM mensagens AS m
    WHERE m.telefone = c.telefone AND m.autor = 'lead' AND m.tipo <> 'reaction'
) AS p
CROSS JOIN LATERAL (
    SELECT min(m.recebida_em) AS primeira_resposta
    FROM mensagens AS m
    WHERE m.telefone = c.telefone AND m.autor <> 'lead' AND m.tipo <> 'reaction'
      AND m.recebida_em >= p.primeira_do_lead
      AND (m.autor = 'corretora'
           OR ((m.recebida_em AT TIME ZONE 'America/Sao_Paulo')::time >= TIME '06:00'
               AND (m.recebida_em AT TIME ZONE 'America/Sao_Paulo')::time < TIME '21:00'))
) AS r
LEFT JOIN turnos AS t ON t.telefone = c.telefone
GROUP BY c.telefone, c.estado, c.motivo_passagem, p.primeira_do_lead, r.primeira_resposta;
