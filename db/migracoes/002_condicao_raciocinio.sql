-- =============================================================================
-- Migração 002 — condição com raciocínio ligado (Claude Haiku 4.5)
--
-- O mesmo modelo passa a ter duas linhas em `modelo`: identificador_api deixa
-- de ser único e `codigo` vira a chave dos scripts. `principal` separa os 7
-- modelos da comparação principal da nova condição.
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/migracoes/002_condicao_raciocinio.sql
-- =============================================================================

BEGIN;

ALTER TABLE modelo
    ADD COLUMN codigo     text,
    ADD COLUMN principal  boolean NOT NULL DEFAULT true,
    ADD COLUMN max_tokens integer CHECK (max_tokens > 0);
UPDATE modelo SET codigo = identificador_api;
ALTER TABLE modelo
    ALTER COLUMN codigo SET NOT NULL,
    ADD CONSTRAINT modelo_codigo_key UNIQUE (codigo),
    DROP CONSTRAINT modelo_identificador_api_key;
COMMENT ON COLUMN modelo.codigo IS
    'Identifica a condição nos scripts. Igual ao identificador_api, exceto quando o mesmo modelo roda em outra configuração (ex.: com raciocínio).';
COMMENT ON COLUMN modelo.principal IS
    'true = um dos 7 modelos da comparação principal. Coleta e estatísticas sem filtro explícito usam só estes.';
COMMENT ON COLUMN modelo.max_tokens IS
    'Limite de saída por chamada. NULL = padrão do orquestrador (4096); com raciocínio, precisa exceder o orçamento dele.';

ALTER TABLE resposta ADD COLUMN resumo_raciocinio text;

INSERT INTO modelo (nome, provedor, identificador_api, codigo, principal, max_tokens,
                    custo_entrada_por_milhao, custo_saida_por_milhao, parametros_api) VALUES
    ('Claude Haiku 4.5 (raciocínio)', 'Anthropic', 'claude-haiku-4-5-20251001',
     'claude-haiku-4-5-20251001-raciocinio', false, 8192, 1.00, 5.00,
     '{"thinking": {"type": "enabled", "budget_tokens": 2048}}');

COMMIT;
