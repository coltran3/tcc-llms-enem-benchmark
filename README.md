# Benchmark de LLMs no ENEM

Pipeline que transforma as provas oficiais do ENEM (PDFs do
INEP) num corpus de questões em PostgreSQL, base para avaliar o desempenho de
modelos de linguagem (LLMs) no exame. Trabalho de Conclusão de Curso em Sistemas
de Informação na Universidade do Estado da Bahia (UNEB).

O corpus tem 1.766 questões das edições de 2016 a 2025. Sete modelos responderam a
cada uma cinco vezes, em um total de 61.810 respostas (ver [Resultados](#resultados)).

O pipeline tem seis etapas, em três blocos. O **ETL** (baixar → parsear →
carregar) constrói um corpus de questões no PostgreSQL e é **reprodutível**: o
banco é uma função pura dos PDFs (pinados por sha256), do código do parser e das
revisões manuais versionadas. A **avaliação** (executar → analisar) submete esse
corpus às LLMs e calcula as estatísticas — depende das APIs (não-determinística),
por isso é idempotente e resumível, não reconstruível bit-a-bit. A **categorização
de erros** classifica o raciocínio das respostas erradas, com uma LLM auxiliar e
anotação humana.

```
            ETL (corpus reprodutível)                avaliação
INEP → download → parse → carregar_bd → PostgreSQL → executar_llms → estatisticas
        (manifest) (memória) (idempotente)  (corpus)  (LLMs→respostas)  (métricas)
```

## Resultados

Acurácia e estabilidade dos sete modelos, sem o modo de raciocínio, nas 1.766
questões (8.830 execuções por modelo):

| Modelo | Acurácia média (%) | Acurácia pela maioria (%) | ASR |
|---|---|---|---|
| Gemini 3.6 Flash | 97,60 | 97,73 | 0,976 |
| GPT-5.6 Sol | 97,55 | 97,79 | 0,976 |
| DeepSeek Flash | 96,09 | 96,66 | 0,945 |
| Kimi K2.6 | 95,98 | 96,32 | 0,951 |
| Claude Haiku 4.5 | 92,96 | 93,77 | 0,898 |
| Sabiazinho-4 | 92,88 | 94,05 | 0,878 |
| GPT-4o mini | 83,20 | 83,86 | 0,768 |

A acurácia média é a proporção de execuções corretas. Pela maioria, a questão conta
como acerto quando ao menos 3 das 5 execuções estão corretas. ASR (*answer stability
rate*) é a proporção de questões com a mesma resposta nas 5 execuções.

Com o modo de raciocínio ligado, em 3 execuções por questão, o Claude Haiku 4.5 passa
de 92,75% para 94,32% de acurácia média.

Os dados estão em `data/snapshots/`:

- `final-2016-2025.dump`: o banco completo (questões, respostas com a cadeia de
  raciocínio e rótulos de erro), gerado com o `pg_dump` do PostgreSQL 18. As
  observações em texto livre da anotação humana não estão incluídas.
- `final-2016-2025_respostas.csv`: uma linha por execução, com a alternativa escolhida
  e o gabarito, sem o texto da resposta. Inclui o Claude Haiku 4.5 com raciocínio.
- `final-2016-2025_erros.csv`: os rótulos de erro da LLM auxiliar e da anotação humana.
  `amostra_kappa` marca os 200 erros da amostra. Neles, `categoria_cega` é o rótulo
  humano dado às cegas, usado no kappa, e `categoria_final` é o rótulo depois da
  revisão das divergências. Os outros 20 rótulos humanos são do piloto.
- `SHA256SUMS`: integridade dos arquivos.

Para restaurar o banco e recalcular as métricas:

```bash
createdb enem_final
pg_restore --no-owner -d enem_final data/snapshots/final-2016-2025.dump
python scripts/estatisticas.py --dsn "dbname=enem_final" --inferencia
python scripts/tabelas_categorizacao.py --dsn "dbname=enem_final"
```

## Requisitos

- Python 3.10+ (usa anotações `list[...]` / `X | None`)
- PostgreSQL 14+ (com o cliente `psql` no PATH para `--recriar-schema`)
- Dependências Python em `requirements.txt`: `requests`, `PyMuPDF`, `psycopg`, `openai`, `python-dotenv`
- Para a etapa 4 (execução): a chave de API de cada provedor, em variável de
  ambiente (`OPENAI_API_KEY`, etc.) — ver "### 4. Execução"

## Setup

```bash
git clone <repo> && cd tcc-llms-enem-benchmark
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Crie o banco e aplique o schema
createdb enem_benchmark
psql -d enem_benchmark -f db/schema.sql
```

A conexão é configurada pela variável `DATABASE_URL` (ou pelo flag `--dsn`); o
padrão é `dbname=enem_benchmark`.

```bash
export DATABASE_URL=postgresql://usuario:senha@localhost:5432/enem_benchmark
```

## Quick start

Reconstruir o corpus (2016–2025, cadernos acessíveis), do zero, em três comandos:

```bash
python scripts/download_provas.py                 # baixa PDFs + manifest.json
python scripts/parse_provas.py                    # (opcional) confere as stats da extração
python scripts/carregar_bd.py --recriar-schema    # reaplica o schema e carrega tudo
```

Confira o resultado:

```sql
SELECT area_codigo, count(*) FILTER (WHERE incluida_corpus) AS corpus, count(*) AS total
FROM vw_questao GROUP BY area_codigo ORDER BY area_codigo;
```

Com o corpus pronto, avalie as LLMs e veja as métricas (etapas 4 e 5):

```bash
export OPENAI_API_KEY=sk-...                       # chave do provedor
python scripts/executar_llms.py --modelo "GPT-4o mini"   # submete o corpus → respostas
python scripts/estatisticas.py                     # acurácia (geral/área) + ASR
```

## Uso por etapa

### 1. Download — `download_provas.py`

Baixa provas e gabaritos oficiais do INEP, valida (magic bytes, tamanho mínimo) e
registra cada arquivo com sha256 em `data/raw/manifest.json`.

A fonte é o **caderno acessível a deficientes visuais** (texto adaptado, com as
figuras trocadas por "Descrição da figura/gráfico"), um por dia:

| Anos | Dia 1 | Dia 2 | PDF da prova |
|---|---|---|---|
| 2016 | CD3 Branco | CD6 Cinza | `…_ledor.pdf` (o gabarito é o do caderno de mesma cor) |
| 2017–2024 | CD9 Laranja | CD11 Laranja | o próprio `…_CD9.pdf` / `…_CD11.pdf` ("Braile e Ledor") |
| 2025 | CD9 Laranja | CD11 Laranja | `…_ledor.pdf` (o CD9/CD11 deste ano não traz as descrições) |

```bash
python scripts/download_provas.py                 # recorte do corpus (2016–2025)
python scripts/download_provas.py --years 2023 2024
python scripts/download_provas.py --kinds prova   # só provas
python scripts/download_provas.py --overwrite     # re-baixa o que já existe
```

As URLs são resolvidas em cascata: **override explícito** (`scripts/overrides_urls.json`,
para anos antigos sem fórmula) **> fórmula da época > erro**. Anos ≥2020 se montam
sozinhos pela fórmula; os gabaritos de 2016–2019 têm nomes irregulares e vêm do
`overrides_urls.json`.
Todo download é restrito ao domínio `download.inep.gov.br`.

> Os PDFs ficam fora do git (`.gitignore`), mas são reproduzíveis pelo script. O
> `manifest.json` é versionado — é o registro de proveniência.

### 2. Parse — `parse_provas.py`

Lê os PDFs e extrai, por questão, enunciado, alternativas A–E e a resposta do
gabarito. É uma **biblioteca**: `carregar_bd.py` a consome em memória, sem JSON
intermediário em disco. Rodar o CLI direto só reporta estatísticas.

```bash
python scripts/parse_provas.py                    # parseia tudo e reporta stats
python scripts/parse_provas.py --only 2025        # só um ano
python scripts/parse_provas.py --lingua espanhol  # língua mantida no corpus (LE)
python scripts/parse_provas.py --dump-json /tmp/dbg   # (debug) grava os JSON
```

A extração é **fiel** (captura todas as questões); a inclusão no corpus é uma
flag reversível. Saem do corpus: figura sem descrição textual, itens de língua
estrangeira não selecionada, anuladas e extração incompleta — todas com
`motivo_exclusao` registrado. Questões com bloco "Descrição d…:" do caderno
adaptado entram com a descrição no enunciado e `depende_descricao = true`.

Para auditar o que o parser descarta como ruído (cabeçalho, rodapé, marca
d'água, número de linha do texto-base), `auditar_ruido.py` grava um CSV com cada
linha descartada, a regra que a descartou e a proveniência da prova:

```bash
python scripts/auditar_ruido.py descartes.csv            # mesmas opções --only/--lingua
```

### 3. Carga — `carregar_bd.py`

Persiste tudo no Postgres de forma **idempotente** (rodar N vezes converge no
mesmo estado) e numa única transação.

```bash
python scripts/carregar_bd.py                     # carga incremental
python scripts/carregar_bd.py --recriar-schema    # rebuild do zero (pede confirmação)
python scripts/carregar_bd.py --recriar-schema --sim  # idem, sem perguntar (CI/script)
python scripts/carregar_bd.py --only 2025
```

> `--recriar-schema` executa `DROP SCHEMA public CASCADE` (apaga tudo) e por isso
> pede confirmação interativa; passe `--sim` para confirmar sem prompt.

### 4. Execução — `executar_llms.py`

Submete o corpus (`incluida_corpus = true`) às LLMs e grava `execucao`/`resposta`.
Monta o prompt zero-shot CoT de `prompts/zero_shot_cot.txt`, chama o provedor de
cada modelo, extrai a alternativa (âncora `RESPOSTA: <letra>`, com reprompt se não
vier letra válida) e persiste. É **idempotente e resumível**: cada execução é uma
linha única `(questão, modelo, fase, nº)` com commit por execução — re-rodar
retoma de onde parou.

```bash
python scripts/executar_llms.py --dry-run --limit 5      # testa o fluxo sem chave, custo nem efeito no banco
python scripts/executar_llms.py --listar-modelos         # modelos do BD + se podem rodar
export OPENAI_API_KEY=sk-...                             # chave do provedor
python scripts/executar_llms.py --modelo "GPT-4o mini"   # roda só esse modelo
python scripts/executar_llms.py --only 2025 --area MT    # filtra ano/área
```

Sem `--modelo`, roda todos os modelos semeados, mas **pula com aviso** os cuja
chave não está no ambiente. Pedir explicitamente um modelo que não pode rodar dá
erro com o motivo. Interromper e rodar de novo o mesmo comando **retoma** a coleta:
execuções concluídas são puladas e as que terminaram em erro são refeitas. Um erro
que se repetiria em toda chamada (chave inválida, sem saldo, sem acesso ao modelo)
interrompe só aquele modelo; os demais seguem, e o comando sai com código 2.

**Integração extensível (ADR-006):** os adaptadores ficam em `scripts/provedores/`,
sob um contrato neutro à API (mensagens `role`/`content`). 6 dos 7 modelos usam o
mesmo adaptador OpenAI-compatível (variando só `base_url`); a **Claude** usa um
adaptador próprio (`anthropic.py`, SDK oficial). As chaves vêm **só de variáveis
de ambiente** (o registro guarda o nome da env, nunca o segredo):

| Provedor | env da chave | modelo | `identificador_api` | `parametros_api` |
|---|---|---|---|---|
| OpenAI | `OPENAI_API_KEY` | GPT-4o mini | `gpt-4o-mini-2024-07-18` | — |
| OpenAI | `OPENAI_API_KEY` | GPT-5.6 Sol | `gpt-5.6-sol` | `reasoning_effort: none` |
| Anthropic | `ANTHROPIC_API_KEY` | Claude Haiku 4.5 | `claude-haiku-4-5-20251001` | — |
| Google | `GEMINI_API_KEY` | Gemini 3.6 Flash | `gemini-3.6-flash` | `reasoning_effort: none` |
| Moonshot AI | `MOONSHOT_API_KEY` | Kimi K2.6 | `kimi-k2.6` | `thinking: disabled` |
| DeepSeek | `DEEPSEEK_API_KEY` | DeepSeek Flash | `deepseek-flash` | `thinking: disabled` |
| Maritaca AI | `MARITACA_API_KEY` | Sabiazinho-4 | `sabiazinho-4-2026-01-06` | — |

Todos os modelos rodam **sem raciocínio**. Os que raciocinam por padrão desligam
isso em `modelo.parametros_api`, que fica no seed e é enviado como está em toda
chamada; assim o BD registra o que foi pedido a cada modelo.

> Ids e endpoints conferidos na doc de cada provedor em 2026-10-24. Prazos que
> limitam a coleta: o GPT-4o mini sai do ar em 2027-01-14; a série K2 da Kimi fecha
> para contas novas em 2026-10-31 e sai do ar até o fim de 2026-12; o preço do
> Gemini 3.6 Flash dobra em 2027-01-01. O Gemini 2.5 Flash não é mais servido a
> contas novas, e no 3.8 Flash o `reasoning_effort: none` não zera o raciocínio,
> por isso o 3.6. O `kimi-k2-0711-preview` e o `deepseek-chat` foram retirados.

### 5. Estatísticas — `estatisticas.py`

Calcula as métricas iniciais sobre as respostas: **acurácia geral** (por modelo),
**acurácia por área** (modelo × LC/CH/CN/MT) e **answer stability rate (ASR)** — a
fração de questões em que o modelo deu a mesma alternativa em todas as execuções
(definição de Onan2026; `ADR = 1 − ASR`). Calcula também a **entropia de Shannon**
das respostas de cada questão (`entropia_respostas`), em base 2 e dividida por
log₂ 5 ≈ 2,32 bits, o que a deixa entre 0 e 1: a tabela traz a média por modelo
sobre todas as questões e a média só entre as instáveis (entropia > 0). A tabela
`padroes_resposta` conta as questões de cada modelo por padrão de repetição das 5
execuções (`5`, `4-1`, `3-2`, ...). Resposta sem letra válida é uma categoria
própria nas três medidas. O script apenas **lê** o banco (não escreve).

```bash
python scripts/estatisticas.py                       # tabelas no terminal
python scripts/estatisticas.py --area MT --only 2025 # filtra área/ano
python scripts/estatisticas.py --modelo "GPT-4o mini"
python scripts/estatisticas.py --formato csv  > stats.csv   # saída p/ máquina
python scripts/estatisticas.py --formato json > stats.json
python scripts/estatisticas.py --inferencia          # + bootstrap, Q de Cochran, McNemar/Holm
```

Com `--inferencia`, o script acrescenta o bloco de inferência, com os parâmetros
fixados na ADR-010 antes da análise (α = 0,05; a unidade de análise é a questão):

- `bootstrap_acuracia` e `bootstrap_diferenca_pares`: intervalo de 95% por percentil,
  com 10.000 réplicas e semente 0, reamostrando questões dentro de cada área. Usam a
  acurácia **média das 5 execuções**; a diferença entre dois modelos é pareada.
- `bootstrap_acuracia_por_area` e `bootstrap_acuracia_por_ano`: o mesmo intervalo
  para a acurácia de cada modelo em cada área e em cada edição, restrito às questões
  do recorte. São descritivos, sem teste entre modelos nem correção de Holm.
- `cochran_q`: teste global sobre a acurácia **binarizada pelo voto da maioria**
  (acerto em pelo menos 3 das 5 execuções).
- `mcnemar_holm`: McNemar exato para cada par de modelos, sobre a mesma acurácia
  binarizada, com o p-valor ajustado por Holm (`p_holm`). As colunas `so_a` e `so_b`
  contam as questões que só um dos dois modelos acertou.
- `bootstrap_consistencia`: intervalo de 95% de ASR, ADR, entropia média e entropia
  média entre as questões instáveis, uma linha por modelo e métrica, pelo mesmo
  *bootstrap* da acurácia (as mesmas questões sorteadas em cada réplica). Na média
  entre as instáveis, `n_questoes` é o número de questões instáveis do modelo.
- `bootstrap_consistencia_por_area` e `bootstrap_consistencia_por_ano`: as mesmas
  medidas restritas às questões do recorte, descritivas. Os parâmetros estão na
  ADR-011.

A inferência exige as 5 execuções de todas as questões para todos os modelos e para
com erro se algum par estiver incompleto. Com `--only`, `--area` ou `--modelo` ela
sai da família dos 21 pares corrigida por Holm e deve ser lida como exploratória.

O SQL é só a fronteira de extração (um *long frame* de `vw_resposta_avaliada` ⋈
`vw_questao`); a agregação é toda em **pandas**. Decisões e a definição do ASR estão
em [`docs/architecture.md`](docs/architecture.md) (ADR-007; a entropia, na ADR-011), incluindo por que o ASR
mede só variância de amostragem (execuções consecutivas) e não *temporal
consistency* à la Onan2026.

### 6. Categorização de erros — `classificar_erros.py`

Classifica o primeiro erro da cadeia de raciocínio em imprecisão factual, falha lógica
ou interpretação semântica equivocada (Zhang et al., 2025). A unidade é o par (questão,
modelo) errado pela maioria das execuções.

```bash
python scripts/classificar_erros.py --auxiliar "Claude Sonnet 5.5"   # propostas da LLM auxiliar
python scripts/classificar_erros.py --sortear-amostra 200            # amostra do kappa
python scripts/anotar_erros.py                                       # anotação às cegas
python scripts/classificar_erros.py --concordancia                   # kappa entre as duas
python scripts/tabelas_categorizacao.py                              # frequências e intervalos
```

O kappa entre a LLM auxiliar e a anotação humana foi de 0,379. Por isso, as frequências
vêm da anotação humana dos 200 erros da amostra.

## Revisão manual

A extração heurística erra (frações empilhadas no PDF, texto-base ausente). As
correções vivem em `data/revisoes/revisoes.json` — a **fonte de verdade
versionada** do conteúdo corrigido. Precedência por questão:

1. **Tem revisão no arquivo** → grava o conteúdo revisado (vence sobre tudo) e
   carimba `revisado_em`/`revisado_por`, travando a linha.
2. **Sem revisão, não flagueada** → grava a extração do parser, exceto se a linha
   já estiver revisada (nunca sobrescreve edição humana).
3. **Flagueada e ainda sem revisão** → entra **pendente** (fora do benchmark até
   conferência humana), para não contaminar o resultado com erro de extração.

Para corrigir uma questão: edite `revisoes.json` (chave `ano, aplicacao, area,
numero, lingua`) e rode `carregar_bd.py` de novo — a linha é atualizada sem
precisar recriar o banco. A fila do que falta revisar:

```sql
SELECT * FROM vw_revisao_pendente;
```

`revisao_grupo_a.md` é um exemplo de checklist de uma rodada de revisão.

## Testes

Os testes cobrem a lógica **pura** (sem rede nem banco): extração da letra,
montagem do prompt, precedência de inclusão na revisão, cobertura do gabarito, o
contrato de string entre o *seed* de modelos e o registro de adaptadores, e o
cálculo das métricas e da inferência da etapa 5. A maioria usa só a biblioteca
padrão (`unittest`); os testes da etapa 5 precisam de `pandas` (e de `statsmodels`,
na inferência) e são **pulados** se eles não estiverem instalados, mantendo a suíte verde num ambiente mínimo:

```bash
python -m unittest discover -s tests
```

## Modelo de dados

Schema em 3FN (`db/schema.sql`). Entidades principais:

| Tabela | Papel |
|---|---|
| `area` | As 4 áreas da Matriz de Referência (LC, CH, CN, MT); unidade de particionamento |
| `edicao` | Ano + tipo de aplicação do exame |
| `prova` | Edição × área ("Matemática 2025"); guarda proveniência (sha256 do PDF) |
| `questao` | Item da prova; flags de corpus e de revisão |
| `alternativa` | As 5 opções A–E de cada questão |
| `gabarito` | Resposta oficial (FK composta garante que a letra existe entre as alternativas) |
| `modelo` | LLM avaliada (com identificador exato de versão) |
| `execucao` | Tentativa de submeter uma questão a um modelo (5 por questão/modelo) |
| `resposta` | Resposta parseada da LLM (alternativa, raciocínio, tokens, logprob) |
| `classificacao_erro` | Taxonomia de erro (factual/lógica/semântica), com dupla anotação |

Atributos derivados (ex.: `acerto`) ficam em **views**, não nas tabelas:
`vw_questao`, `vw_revisao_pendente`, `vw_resposta_avaliada`.

> As tabelas `modelo`/`execucao`/`resposta` são populadas pela etapa 4
> (`executar_llms.py`) e lidas pela etapa 5 (`estatisticas.py`, via
> `vw_resposta_avaliada`). A `classificacao_erro` é populada pela etapa 6.

## Estrutura do projeto

```
.
├── scripts/
│   ├── download_provas.py    # etapa 1: baixa PDFs + manifest
│   ├── parse_provas.py       # etapa 2: PDF → questões (biblioteca)
│   ├── auditar_ruido.py      # auditoria das linhas descartadas como ruído (CSV)
│   ├── carregar_bd.py        # etapa 3: carga idempotente no Postgres
│   ├── executar_llms.py      # etapa 4: submete o corpus às LLMs → execucao/resposta
│   ├── estatisticas.py       # etapa 5: acurácia, ASR e inferência (lê o BD, pandas)
│   ├── classificar_erros.py  # etapa 6: categoria de erro pela LLM auxiliar e kappa
│   ├── anotar_erros.py       # etapa 6: anotação humana às cegas (página local)
│   ├── tabelas_categorizacao.py # etapa 6: frequências por área e por modelo
│   ├── comparar_raciocinio.py # Claude Haiku 4.5 com e sem raciocínio
│   ├── provedores/           # camada de integração (adaptadores de LLM, ADR-006)
│   │   ├── base.py           #   contrato neutro à API (ProvedorLLM, Requisicao/Resposta) + ProvedorAPI (regras comuns)
│   │   ├── openai_compat.py  #   adaptador OpenAI-compatível (6 dos 7 modelos)
│   │   ├── anthropic.py      #   adaptador da Claude (SDK anthropic)
│   │   └── registro.py       #   provedor → adaptador/env/base_url (ponto de extensão)
│   ├── cores.py              # vocabulário de cores de caderno (compartilhado)
│   ├── jsonio.py             # leitura/escrita atômica de JSON (compartilhado)
│   └── overrides_urls.json   # URLs explícitas (anos sem fórmula)
├── tests/                    # testes das funções puras (unittest, sem rede/banco)
├── prompts/
│   ├── zero_shot_cot.txt     # template do prompt (zero-shot CoT)
│   └── classificacao_erro.txt # prompt da LLM auxiliar
├── db/
│   └── schema.sql            # modelo relacional 3FN + views + seed (áreas, modelos)
├── data/
│   ├── raw/                  # PDFs (ignorados) + manifest.json (versionado)
│   ├── revisoes/revisoes.json# revisões manuais (fonte de verdade versionada)
│   └── snapshots/            # resultados finais e prova de conceito
├── docs/
│   └── architecture.md       # decisões de design (ADRs) e avaliação
├── revisao_grupo_a.md        # exemplo de checklist de revisão
├── LICENSE
└── requirements.txt
```

## Reprodutibilidade

O banco é uma **função pura** de três entradas, todas versionadas ou pinadas:

1. **PDFs** — fixados por sha256 no `manifest.json` (troca silenciosa é detectada).
2. **Código do parser** — versionado no git.
3. **Revisões** — `data/revisoes/revisoes.json`, com histórico no `git log`.

Logo, `carregar_bd.py --recriar-schema` reconstrói o corpus a partir das mesmas
entradas. Isso vale para o **corpus** (etapas 1–3); os resultados da **execução**
(etapa 4) dependem das LLMs e não são determinísticos — por isso `execucao`/
`resposta` são idempotentes e resumíveis, não reconstruíveis bit-a-bit. Decisões
de arquitetura detalhadas em [`docs/architecture.md`](docs/architecture.md).

## Prova de conceito (2015 + 2025)

A prova de conceito (corpus 2015 + 2025, 1350 execuções do GPT-4o mini) está congelada antes da
troca de recorte para 2016–2025 (ADR-008):

- **Código/corpus:** tag `poc-2015-2025` (`git checkout poc-2015-2025`).
- **Banco completo:** `data/snapshots/poc-2015-2025.dump`.
- **Respostas por chave natural:** `data/snapshots/poc-2015-2025_respostas.csv`.
- **Integridade:** `data/snapshots/SHA256SUMS`.

Para restaurar e recalcular as métricas:

```bash
createdb enem_benchmark_poc
pg_restore -d enem_benchmark_poc data/snapshots/poc-2015-2025.dump
python scripts/estatisticas.py --dsn "dbname=enem_benchmark_poc"
```

## Documentação relacionada

- [`docs/architecture.md`](docs/architecture.md) — decisões de design (ADRs).

## Licença

O código está sob a licença [MIT](LICENSE). Ela não cobre o conteúdo das provas do
ENEM, que é do INEP e dos autores dos textos citados nas questões.
