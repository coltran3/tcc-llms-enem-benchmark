-- =============================================================================
-- Migração 003 — adjudicação das divergências da amostra do kappa
--
-- Depois do kappa, o pesquisador revisou as divergências com a LLM auxiliar e
-- trocou parte dos próprios rótulos. `categoria` passa a ser o rótulo final;
-- `categoria_cega` guarda o rótulo da anotação às cegas, para o kappa continuar
-- reproduzível.
--   psql "$DATABASE_URL" -v ON_ERROR_STOP=1 -f db/migracoes/003_adjudicacao.sql
-- =============================================================================

BEGIN;

ALTER TABLE classificacao_erro ADD COLUMN categoria_cega categoria_erro;
COMMENT ON COLUMN classificacao_erro.categoria_cega IS
    'Rótulo da anotação às cegas, preenchido só quando a adjudicação mudou a categoria. O kappa usa coalesce(categoria_cega, categoria).';

COMMIT;
