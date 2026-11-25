-- =============================================================================
-- Migração 001 — categorização de erros (etapa 6)
--
-- Leva um banco criado antes de 2026-11-25 ao estado de db/schema.sql nas
-- tabelas da categorização, sem tocar a coleta. classificacao_erro estava vazia.
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/migracoes/001_categorizacao_erros.sql
-- =============================================================================

BEGIN;

ALTER TYPE categoria_erro ADD VALUE IF NOT EXISTS 'nao_classificavel';

CREATE TABLE modelo_auxiliar (
    id                       smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    nome                     text    NOT NULL UNIQUE,
    provedor                 text    NOT NULL,
    identificador_api        text    NOT NULL UNIQUE,
    custo_entrada_por_milhao numeric(10,4),
    custo_saida_por_milhao   numeric(10,4),
    parametros_api           jsonb   NOT NULL DEFAULT '{}'
);
COMMENT ON TABLE modelo_auxiliar IS
    'LLM auxiliar da categorização de erros (propõe a categoria; o rótulo final é o do pesquisador).';

INSERT INTO modelo_auxiliar (nome, provedor, identificador_api,
                             custo_entrada_por_milhao, custo_saida_por_milhao, parametros_api) VALUES
    ('Claude Sonnet 5.5', 'Anthropic', 'claude-sonnet-5-5', 2.00, 10.00,
     '{"output_config": {"effort": "medium"}}'),
    ('Gemini 4 Hydrogen', 'Google', 'gemini-4-hydrogen', 1.50, 7.50,
     '{"reasoning_effort": "medium"}'),
    ('Gemini 4 Carbon',   'Google', 'gemini-4-carbon',   4.00, 20.00,
     '{"reasoning_effort": "medium"}'),
    ('Gemini 4 Neon',     'Google', 'gemini-4-neon',     3.00, 15.00,
     '{"reasoning_effort": "medium"}');

ALTER TABLE classificacao_erro
    DROP CONSTRAINT classificacao_erro_execucao_id_classificado_por_key,
    ADD COLUMN modelo_auxiliar_id smallint REFERENCES modelo_auxiliar(id),
    ADD COLUMN trecho_erro        text,
    ADD COLUMN justificativa      text,
    ADD COLUMN texto_bruto        text,
    ADD COLUMN tokens_entrada     integer CHECK (tokens_entrada >= 0),
    ADD COLUMN tokens_saida       integer CHECK (tokens_saida >= 0),
    ADD COLUMN modelo_retornado   text,
    ADD COLUMN motivo_parada      text,
    ADD COLUMN iniciada_em        timestamptz,
    ADD COLUMN anotada_em         timestamptz NOT NULL DEFAULT now(),
    ADD CHECK ((classificado_por = 'llm_auxiliar') = (modelo_auxiliar_id IS NOT NULL)),
    ADD UNIQUE NULLS NOT DISTINCT (execucao_id, classificado_por, modelo_auxiliar_id);
COMMENT ON TABLE classificacao_erro IS
    'Categorização do erro a partir da cadeia de raciocínio (factual/lógica/semântica/não classificável).';
COMMENT ON COLUMN classificacao_erro.categoria IS
    'nao_classificavel: a cadeia não tem passo em que o erro possa ser localizado.';

CREATE TABLE amostra_concordancia (
    execucao_id bigint      PRIMARY KEY REFERENCES resposta(execucao_id) ON DELETE CASCADE,
    semente     integer     NOT NULL,
    sorteada_em timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE amostra_concordancia IS
    'Amostra do kappa de Cohen: o pesquisador anota estes erros às cegas, sem ver a proposta da LLM auxiliar.';

COMMIT;
