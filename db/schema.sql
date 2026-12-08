-- =============================================================================
-- Schema do banco de dados — Benchmark de LLMs no ENEM
-- SGBD alvo: PostgreSQL 14+
-- Normalização: 3FN (sem atributos derivados/redundantes persistidos)
--
-- Entidades da task:
--   area (matriz)  prova/edicao  questao  gabarito  modelo  execucao  resposta
--
-- Requisito de particionamento por matriz:
--   "matriz" == "área da Matriz de Referência" (4: LC, CH, CN, MT).
--   A matriz de uma questão é determinada por: questao -> prova -> area.
--   A entrega particionada por matriz é um filtro: prova.area_id = :area.
-- =============================================================================

BEGIN;

-- ----------------------------------------------------------------------------
-- Tipos enumerados (domínios fechados e estáveis)
-- ----------------------------------------------------------------------------
CREATE TYPE tipo_aplicacao  AS ENUM ('regular', 'reaplicacao', 'digital', 'ppl');
CREATE TYPE fase_execucao   AS ENUM ('inicial', 'reavaliacao');
CREATE TYPE status_execucao AS ENUM ('pendente', 'concluida', 'erro');
CREATE TYPE categoria_erro  AS ENUM ('factual', 'logica', 'semantica', 'nao_classificavel');
CREATE TYPE autor_anotacao  AS ENUM ('llm_auxiliar', 'pesquisador');

-- ----------------------------------------------------------------------------
-- area  (Matriz de Referência) — unidade de particionamento das questões
-- ----------------------------------------------------------------------------
CREATE TABLE area (
    id     smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    codigo text     NOT NULL UNIQUE,   -- 'LC', 'CH', 'CN', 'MT'
    nome   text     NOT NULL UNIQUE    -- 'Linguagens, Códigos e suas Tecnologias' ...
);
COMMENT ON TABLE area IS
    'Área do conhecimento do ENEM (Linguagens, Ciências Humanas, Ciências da Natureza, Matemática), definida na Matriz de Referência. Unidade de particionamento das questões entregues às LLMs.';

-- As 4 áreas são um domínio fixo da Matriz de Referência; semeadas aqui para o
-- schema ser autossuficiente e reprodutível (id é IDENTITY, não fixado).
INSERT INTO area (codigo, nome) VALUES
    ('LC', 'Linguagens, Códigos e suas Tecnologias'),
    ('CH', 'Ciências Humanas e suas Tecnologias'),
    ('CN', 'Ciências da Natureza e suas Tecnologias'),
    ('MT', 'Matemática e suas Tecnologias');

-- ----------------------------------------------------------------------------
-- edicao  (o "ano"/aplicação do exame)
-- Separada de prova para não repetir metadados da edição entre as 4 áreas.
-- ----------------------------------------------------------------------------
CREATE TABLE edicao (
    id        smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    ano       smallint       NOT NULL CHECK (ano BETWEEN 2009 AND 2100),
    aplicacao tipo_aplicacao NOT NULL DEFAULT 'regular',
    UNIQUE (ano, aplicacao)
);
COMMENT ON TABLE edicao IS 'Edição do ENEM (ano + tipo de aplicação).';

-- ----------------------------------------------------------------------------
-- prova  = combinação edição × área ("Matemática 2020", "Linguagens 2015")
-- ----------------------------------------------------------------------------
CREATE TABLE prova (
    id          integer  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    edicao_id   smallint NOT NULL REFERENCES edicao(id),
    area_id     smallint NOT NULL REFERENCES area(id),
    caderno_cor text,   -- cor do caderno-fonte; define a ordenação a que questao.numero se refere
    -- Proveniência da extração (auditoria/reprodutibilidade): o sha256 fixa o
    -- PDF-fonte exato casado com o manifest.json, tornando o BD função pura dele.
    prova_arquivo    text,   -- caminho do PDF de prova no manifest
    prova_sha256     text,   -- hash do PDF de prova
    gabarito_arquivo text,
    gabarito_sha256  text,
    UNIQUE (edicao_id, area_id)
);
COMMENT ON TABLE prova IS 'Prova de uma área numa edição do ENEM.';
COMMENT ON COLUMN prova.caderno_cor IS
    'Cor do caderno usado como fonte. Só uma cor por prova; as cores apenas alternam a ordem das questões, então registra-se a proveniência da numeração. NULL se não registrado.';
-- Filtro de particionamento por área (prova.area_id = :area); o UNIQUE
-- (edicao_id, area_id) lidera por edicao_id e não cobre esse acesso.
CREATE INDEX prova_area_idx ON prova (area_id);

-- ----------------------------------------------------------------------------
-- questao
-- A matriz/área e o ano são derivados via prova (não duplicados aqui).
-- ----------------------------------------------------------------------------
CREATE TABLE questao (
    id              integer  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    prova_id        integer  NOT NULL REFERENCES prova(id),
    numero          smallint NOT NULL,           -- número do item na prova, conforme a cor do caderno em prova.caderno_cor
    lingua          text     CHECK (lingua IN ('ingles', 'espanhol')),  -- só itens de Língua Estrangeira; NULL caso contrário
    enunciado       text     NOT NULL,
    anulada         boolean  NOT NULL DEFAULT false,  -- anulada pelo INEP
    incluida_corpus boolean  NOT NULL DEFAULT true,   -- false = excluída (ex.: figura sem descrição)
    motivo_exclusao text,
    depende_descricao boolean NOT NULL DEFAULT false, -- texto traz descrição de elemento visual
    -- Revisão manual (fluxo em docs/architecture.md, ADR-004): o parser sinaliza
    -- extração suspeita (revisar_manual=true); a revisão humana, versionada em
    -- data/revisoes/revisoes.json, carimba revisado_em. revisado_em IS NOT NULL ==
    -- linha TRAVADA: o loader nunca a sobrescreve com a extração automática.
    revisar_manual  boolean  NOT NULL DEFAULT false,
    motivo_revisao  text,
    revisado_em     timestamptz,
    revisado_por    text,
    CHECK (incluida_corpus OR motivo_exclusao IS NOT NULL),
    CHECK (revisado_em IS NOT NULL OR revisado_por IS NULL)
);
-- Número é único na prova; itens de LE (inglês/espanhol) compartilham número.
CREATE UNIQUE INDEX questao_prova_numero_lingua_uniq
    ON questao (prova_id, numero, COALESCE(lingua, ''));
CREATE INDEX questao_prova_idx ON questao (prova_id);
COMMENT ON COLUMN questao.lingua IS
    'Idioma do item de Língua Estrangeira (Linguagens). NULL para os demais itens.';
COMMENT ON COLUMN questao.depende_descricao IS
    'true se o enunciado ou uma alternativa traz bloco "Descrição d…:" do caderno adaptado (figura, gráfico, quadro…). A LLM lê a descrição, não o elemento visual; separa esse estrato na análise.';

-- ----------------------------------------------------------------------------
-- alternativa  (as 5 opções A–E de cada questão)
-- ----------------------------------------------------------------------------
CREATE TABLE alternativa (
    questao_id integer NOT NULL REFERENCES questao(id) ON DELETE CASCADE,
    letra      char(1) NOT NULL CHECK (letra IN ('A', 'B', 'C', 'D', 'E')),
    texto      text    NOT NULL,
    PRIMARY KEY (questao_id, letra)
);

-- ----------------------------------------------------------------------------
-- gabarito  (resposta oficial — 1:1 com questao)
-- FK composta garante que a letra correta existe entre as alternativas.
-- ----------------------------------------------------------------------------
CREATE TABLE gabarito (
    questao_id    integer PRIMARY KEY REFERENCES questao(id) ON DELETE CASCADE,
    letra_correta char(1) NOT NULL,
    fonte         text,   -- ex.: 'INEP 2020 — gabarito oficial'
    FOREIGN KEY (questao_id, letra_correta) REFERENCES alternativa(questao_id, letra)
);
COMMENT ON TABLE gabarito IS 'Gabarito oficial do INEP, referência para marcação de acerto/erro.';

-- ----------------------------------------------------------------------------
-- modelo  (LLM avaliada)
-- ----------------------------------------------------------------------------
CREATE TABLE modelo (
    id                       smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    nome                     text    NOT NULL,        -- 'GPT-4o mini'
    provedor                 text    NOT NULL,        -- 'OpenAI'
    identificador_api        text    NOT NULL,        -- 'gpt-4o-mini-2024-07-18'
    codigo                   text    UNIQUE,          -- chave dos scripts; NOT NULL após o seed
    principal                boolean NOT NULL DEFAULT true,
    max_tokens               integer CHECK (max_tokens > 0),
    expoe_logprobs           boolean NOT NULL DEFAULT false,
    custo_entrada_por_milhao numeric(10,4),           -- USD por 1M tokens (opcional)
    custo_saida_por_milhao   numeric(10,4),
    parametros_api           jsonb   NOT NULL DEFAULT '{}'
);
COMMENT ON TABLE modelo IS 'LLM avaliada, com identificador exato de versão para reprodutibilidade.';
COMMENT ON COLUMN modelo.parametros_api IS
    'Campos próprios do modelo enviados como estão em toda chamada (ex.: raciocínio desligado). Registra no BD exatamente o que a coleta pediu a cada modelo.';
COMMENT ON COLUMN modelo.codigo IS
    'Identifica a condição nos scripts. Igual ao identificador_api, exceto quando o mesmo modelo roda em outra configuração (ex.: com raciocínio).';
COMMENT ON COLUMN modelo.principal IS
    'true = um dos 7 modelos da comparação principal. Coleta e estatísticas sem filtro explícito usam só estes.';
COMMENT ON COLUMN modelo.max_tokens IS
    'Limite de saída por chamada. NULL = padrão do orquestrador (4096); com raciocínio, precisa exceder o orçamento dele.';

-- As 7 LLMs do benchmark, semeadas aqui (como as áreas) para o schema ser
-- autossuficiente e reprodutível. 'provedor' casa com o registro de adaptadores
-- em scripts/provedores/registro.py, 'identificador_api' fixa a versão exata onde
-- o provedor oferece pin. Ids e prazos conferidos na doc de cada provedor em 2026-10-24.
-- Todos rodam sem raciocínio: os que raciocinam por padrão desligam em parametros_api.
INSERT INTO modelo (nome, provedor, identificador_api, expoe_logprobs,
                    custo_entrada_por_milhao, custo_saida_por_milhao, parametros_api) VALUES
    -- deprecated em 2026-10-14, sai do ar em 2027-01-14
    ('GPT-4o mini',      'OpenAI',      'gpt-4o-mini-2024-07-18',     true,  0.15, 0.60, '{}'),
    ('Claude Haiku 4.5', 'Anthropic',   'claude-haiku-4-5-20251001',  false, 1.00, 5.00, '{}'),
    -- sem pin, a 2.5 está fechada a contas novas. Preço dobra em 2027-01-01.
    -- "none" zera os tokens de raciocínio (na 3.8 não zera, por isso a 3.6)
    ('Gemini 3.6 Flash', 'Google',      'gemini-3.6-flash',           false, 0.75, 3.75,
     '{"reasoning_effort": "none"}'),
    -- sem pin, a série K2 fecha para contas novas em 2026-10-31 e sai até o fim de 2026-12
    ('Kimi K2.6',        'Moonshot AI', 'kimi-k2.6',                  false, NULL, NULL,
     '{"thinking": {"type": "disabled"}}'),
    -- sem pin: hoje servido pelo DeepSeek-V4.1-Flash-1017, preço varia por horário
    ('DeepSeek Flash',   'DeepSeek',    'deepseek-flash',             false, NULL, NULL,
     '{"thinking": {"type": "disabled"}}'),
    -- preço em BRL (R$ 1,00 / R$ 4,00), fora da unidade das colunas
    ('Sabiazinho-4',     'Maritaca AI', 'sabiazinho-4-2026-01-06',    false, NULL, NULL, '{}'),
    -- sem pin. Preço promocional até pelo menos 2026-11-21 (lançamento: 5,00 / 30,00)
    ('GPT-5.6 Sol',      'OpenAI',      'gpt-5.6-sol',                false, 4.00, 20.00,
     '{"reasoning_effort": "none"}');
UPDATE modelo SET codigo = identificador_api;
ALTER TABLE modelo ALTER COLUMN codigo SET NOT NULL;

-- Condição com raciocínio (objetivo acrescentado após a pré-banca): o mesmo Haiku,
-- 3 execuções no corpus inteiro, comparado às 3 primeiras execuções sem raciocínio.
INSERT INTO modelo (nome, provedor, identificador_api, codigo, principal, max_tokens,
                    custo_entrada_por_milhao, custo_saida_por_milhao, parametros_api) VALUES
    ('Claude Haiku 4.5 (raciocínio)', 'Anthropic', 'claude-haiku-4-5-20251001',
     'claude-haiku-4-5-20251001-raciocinio', false, 8192, 1.00, 5.00,
     '{"thinking": {"type": "enabled", "budget_tokens": 2048}}');

-- ----------------------------------------------------------------------------
-- execucao  (uma "tentativa" do desenho experimental)
-- Grão: (questao, modelo, fase, numero_execucao). 5 execuções por questão/modelo.
-- ----------------------------------------------------------------------------
CREATE TABLE execucao (
    id              bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    questao_id      integer  NOT NULL REFERENCES questao(id),
    modelo_id       smallint NOT NULL REFERENCES modelo(id),
    fase            fase_execucao   NOT NULL DEFAULT 'inicial',
    numero_execucao smallint NOT NULL CHECK (numero_execucao BETWEEN 1 AND 5),
    temperatura     numeric(4,3)    CHECK (temperatura >= 0),
    semente         integer,
    status         status_execucao NOT NULL DEFAULT 'pendente',
    iniciada_em     timestamptz,
    finalizada_em   timestamptz,
    UNIQUE (questao_id, modelo_id, fase, numero_execucao)
);
CREATE INDEX execucao_questao_idx ON execucao (questao_id);
CREATE INDEX execucao_modelo_idx  ON execucao (modelo_id);
COMMENT ON TABLE execucao IS
    'Tentativa independente de submeter uma questão a um modelo (5 por questão/modelo na fase inicial; reavaliação para itens errados).';
COMMENT ON COLUMN execucao.temperatura IS
    'Temperatura enviada à API. NULL = não enviada: usa o padrão da API (default do benchmark), para que as 5 execuções por questão/modelo capturem variância.';
COMMENT ON COLUMN execucao.semente IS
    'Semente (executar_llms.py --semente) da ordem aleatória das chamadas no lote que gravou esta execução (ADR-007). NULL = gravada antes de a semente ser registrada (teste de fumaça).';

-- ----------------------------------------------------------------------------
-- resposta  (resposta da LLM — 1:1 com execucao)
-- Separa o EVENTO (execucao) do CONTEÚDO observado (resposta).
-- 'acerto' NÃO é persistido: é derivável de letra_escolhida × gabarito.
-- ----------------------------------------------------------------------------
CREATE TABLE resposta (
    execucao_id         bigint  PRIMARY KEY REFERENCES execucao(id) ON DELETE CASCADE,
    letra_escolhida     char(1) CHECK (letra_escolhida IN ('A', 'B', 'C', 'D', 'E')), -- NULL se nenhuma alternativa válida
    cadeia_raciocinio   text,            -- CoT extraída pelo parser
    resumo_raciocinio   text,            -- resumo do raciocínio interno (Anthropic, raciocínio ligado)
    texto_bruto         text    NOT NULL,-- saída integral do modelo
    tokens_entrada      integer CHECK (tokens_entrada >= 0),
    tokens_saida        integer CHECK (tokens_saida >= 0),
    logprob_escolhida   double precision,-- logprob da alternativa escolhida (INATIVO — ver comentário)
    num_reapresentacoes smallint NOT NULL DEFAULT 0,  -- reprompts até obter alternativa válida
    modelo_retornado    text,            -- campo 'model' da resposta da API
    system_fingerprint  text,            -- config de backend (OpenAI); NULL se o provedor não envia
    motivo_parada       text,            -- finish_reason / stop_reason, valor cru do provedor
    respondida_em       timestamptz
);
CREATE INDEX resposta_letra_idx ON resposta (letra_escolhida);
COMMENT ON TABLE resposta IS 'Resultado parseado de uma execução: alternativa escolhida, raciocínio, tokens e logprob.';
COMMENT ON COLUMN resposta.modelo_retornado IS
    'Versão que a API diz ter servido. Acusa troca de modelo atrás de um identificador sem data durante a coleta (ADR-007).';
COMMENT ON COLUMN resposta.motivo_parada IS
    'Por que a última chamada parou, no vocabulário do provedor (OpenAI-compat: stop/length/content_filter; Anthropic: end_turn/max_tokens/refusal). Separa resposta cortada pelo limite de tokens de resposta sem letra.';
COMMENT ON COLUMN resposta.logprob_escolhida IS
    'Logprob do token da alternativa escolhida. INATIVO: o adaptador não alinha token<->letra, então fica sempre NULL — não assuma o dado na análise.';

-- ----------------------------------------------------------------------------
-- modelo_auxiliar  (LLM que propõe a categoria do erro; não é avaliada)
-- Separada de `modelo` para a coleta (executar_llms.py, que roda todos os
-- modelos por padrão) e as estatísticas nunca a tomarem por modelo avaliado.
-- ----------------------------------------------------------------------------
CREATE TABLE modelo_auxiliar (
    id                       smallint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    nome                     text    NOT NULL UNIQUE,
    provedor                 text    NOT NULL,        -- casa com scripts/provedores/registro.py
    identificador_api        text    NOT NULL UNIQUE,
    custo_entrada_por_milhao numeric(10,4),           -- USD por 1M tokens
    custo_saida_por_milhao   numeric(10,4),           -- USD por 1M tokens, raciocínio incluído
    parametros_api           jsonb   NOT NULL DEFAULT '{}'
);
COMMENT ON TABLE modelo_auxiliar IS
    'LLM auxiliar da categorização de erros (propõe a categoria; o rótulo final é o do pesquisador).';

-- Candidatas do piloto, todas com raciocínio em esforço médio. Preços conferidos
-- nas páginas oficiais em 2026-11-25.
INSERT INTO modelo_auxiliar (nome, provedor, identificador_api,
                             custo_entrada_por_milhao, custo_saida_por_milhao, parametros_api) VALUES
    -- raciocínio adaptativo é o padrão; o esforço padrão é "high"
    ('Claude Sonnet 5.5', 'Anthropic', 'claude-sonnet-5-5', 2.00, 10.00,
     '{"output_config": {"effort": "medium"}}'),
    -- o raciocínio não desliga na série 4; o padrão do Hydrogen e do Neon é "high"
    ('Gemini 4 Hydrogen', 'Google', 'gemini-4-hydrogen', 1.50, 7.50,
     '{"reasoning_effort": "medium"}'),
    -- promocional 2,00 / 10,00 até 2026-11-30; registrado o preço a partir de 2026-12-01
    ('Gemini 4 Carbon',   'Google', 'gemini-4-carbon',   4.00, 20.00,
     '{"reasoning_effort": "medium"}'),
    ('Gemini 4 Neon',     'Google', 'gemini-4-neon',     3.00, 15.00,
     '{"reasoning_effort": "medium"}');

-- ----------------------------------------------------------------------------
-- classificacao_erro  (extensão — taxonomia de erros de Zhang2025)
-- Permite dupla anotação (LLM auxiliar + pesquisador) para o kappa de Cohen.
-- Uma proposta por (execução, modelo auxiliar): o piloto compara candidatas
-- nos mesmos erros, e a análise filtra pela escolhida.
-- ----------------------------------------------------------------------------
CREATE TABLE classificacao_erro (
    id                 bigint   GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    execucao_id        bigint   NOT NULL REFERENCES resposta(execucao_id) ON DELETE CASCADE,
    categoria          categoria_erro  NOT NULL,
    categoria_cega     categoria_erro,  -- rótulo às cegas, se a adjudicação o trocou
    classificado_por   autor_anotacao  NOT NULL,
    modelo_auxiliar_id smallint REFERENCES modelo_auxiliar(id),
    trecho_erro        text,            -- passagem da cadeia onde está o primeiro erro
    justificativa      text,
    observacao         text,
    texto_bruto        text,            -- saída integral da LLM auxiliar
    tokens_entrada     integer CHECK (tokens_entrada >= 0),
    tokens_saida       integer CHECK (tokens_saida >= 0),  -- raciocínio incluído
    modelo_retornado   text,
    motivo_parada      text,
    iniciada_em        timestamptz,
    anotada_em         timestamptz NOT NULL DEFAULT now(),
    CHECK ((classificado_por = 'llm_auxiliar') = (modelo_auxiliar_id IS NOT NULL)),
    UNIQUE NULLS NOT DISTINCT (execucao_id, classificado_por, modelo_auxiliar_id)
);
COMMENT ON TABLE classificacao_erro IS
    'Categorização do erro a partir da cadeia de raciocínio (factual/lógica/semântica/não classificável).';
COMMENT ON COLUMN classificacao_erro.categoria IS
    'nao_classificavel: a cadeia não tem passo em que o erro possa ser localizado.';
COMMENT ON COLUMN classificacao_erro.categoria_cega IS
    'Rótulo da anotação às cegas, preenchido só quando a adjudicação mudou a categoria. O kappa usa coalesce(categoria_cega, categoria).';

-- ----------------------------------------------------------------------------
-- amostra_concordancia  (erros que o pesquisador anota sem ver a proposta)
-- Sorteada uma vez, antes da revisão, com o mesmo número de erros por modelo.
-- ----------------------------------------------------------------------------
CREATE TABLE amostra_concordancia (
    execucao_id bigint      PRIMARY KEY REFERENCES resposta(execucao_id) ON DELETE CASCADE,
    semente     integer     NOT NULL,
    sorteada_em timestamptz NOT NULL DEFAULT now()
);
COMMENT ON TABLE amostra_concordancia IS
    'Amostra do kappa de Cohen: o pesquisador anota estes erros às cegas, sem ver a proposta da LLM auxiliar.';

-- ============================================================================
-- Views de conveniência (atributos derivados ficam aqui, não nas tabelas)
-- ============================================================================

-- Questão com sua matriz/área, edição e flags de corpus já resolvidos.
CREATE VIEW vw_questao AS
SELECT q.id           AS questao_id,
       e.ano,
       e.aplicacao,
       a.id           AS area_id,
       a.codigo       AS area_codigo,
       a.nome         AS area_nome,
       q.numero,
       q.lingua,
       q.anulada,
       q.incluida_corpus,
       q.depende_descricao,
       q.revisar_manual,
       q.revisado_em,
       (q.revisado_em IS NOT NULL) AS revisada
FROM   questao q
JOIN   prova  p ON p.id = q.prova_id
JOIN   edicao e ON e.id = p.edicao_id
JOIN   area   a ON a.id = p.area_id;

-- Fila de revisão manual: itens flagueados pelo parser e ainda não revisados.
-- É por aqui que o revisor descobre o que falta corrigir em data/revisoes/.
CREATE VIEW vw_revisao_pendente AS
SELECT q.id        AS questao_id,
       e.ano,
       e.aplicacao,
       a.codigo     AS area,
       q.numero,
       q.lingua,
       q.motivo_revisao,
       q.enunciado
FROM   questao q
JOIN   prova  p ON p.id = q.prova_id
JOIN   edicao e ON e.id = p.edicao_id
JOIN   area   a ON a.id = p.area_id
WHERE  q.revisar_manual AND q.revisado_em IS NULL
ORDER  BY e.ano, a.codigo, q.numero;

-- Resposta já avaliada (acerto = letra_escolhida × gabarito).
-- COALESCE para false: quando o modelo não dá alternativa válida (letra_escolhida
-- NULL), a comparação seria NULL e AVG(acerto::int) descartaria a linha, inflando
-- a acurácia. Sem resposta válida conta como ERRO.
CREATE VIEW vw_resposta_avaliada AS
SELECT ex.id              AS execucao_id,
       ex.questao_id,
       ex.modelo_id,
       ex.fase,
       ex.numero_execucao,
       r.letra_escolhida,
       g.letra_correta,
       COALESCE(r.letra_escolhida = g.letra_correta, false) AS acerto,
       r.cadeia_raciocinio,
       r.tokens_entrada,
       r.tokens_saida,
       r.logprob_escolhida
FROM   execucao  ex
JOIN   resposta  r ON r.execucao_id = ex.id
JOIN   gabarito  g ON g.questao_id  = ex.questao_id;

COMMIT;
