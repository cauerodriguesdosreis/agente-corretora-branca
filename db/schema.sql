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

-- Ligado na criação. ON CONFLICT DO NOTHING: rodar o script de novo nunca
-- religa um agente que a corretora desligou. Sem esta linha, o agente conta
-- como desligado (app/repositorio.py).
INSERT INTO controle_agente (id, agente_ligado) VALUES (1, true)
ON CONFLICT (id) DO NOTHING;
