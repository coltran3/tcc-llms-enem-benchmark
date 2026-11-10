# Arquitetura — POC do Benchmark de LLMs no ENEM

Avaliação da arquitetura do pipeline e registro das decisões de design (ADRs) que
a sustentam. Acompanha o `code-review.md`.

## Visão geral

A POC é um pipeline de cinco etapas: as três primeiras (ETL) transformam PDFs do
INEP num corpus de questões em Postgres; a quarta submete esse corpus às LLMs e
grava as respostas; a quinta lê essas respostas e calcula as estatísticas
(acurácia, ASR).

```
INEP (PDFs)                                              Postgres
    │                                                       ▲
    ▼                                                       │
download_provas.py ──► data/raw/*.pdf + manifest.json       │
  (resolve URL,           (sha256 pinado)                   │
   baixa, valida)              │                            │
                               ▼                            │
                       parse_provas.py  ──(em memória)──► carregar_bd.py
                        (PDF → questões;     dicts          (upsert idempotente,
                         extração fiel +                     aplica revisões,
                         política de corpus)                 1 transação)
                               ▲                                  │
                               │                                  ▼
                       data/revisoes/revisoes.json      [ corpus: questao /
                         (revisões versionadas)           alternativa / gabarito ]
                                                                  │ incluida_corpus
                                                                  ▼
                  prompts/zero_shot_cot.txt ─────► executar_llms.py ──► execucao /
                                                   (monta prompt,        resposta
                                                    extrai letra,            │
                                                    reprompt; idempotente)   │
                                                          │                  ▼
                                          scripts/provedores/        estatisticas.py ──► acurácia
                                          (adaptadores de LLM)        (lê vw_resposta_    (geral/área),
                                          OpenAI-compat ×6            avaliada; pandas)    ASR/ADR
                                          · Anthropic ×1
```

Princípio central das etapas 1–3: **o corpus é uma função pura de `(PDFs, código
do parser, revisões)`** — tudo versionado ou pinado por hash, carga idempotente e
terminal, corpus reconstruível bit-a-bit. A etapa 4 é deliberadamente diferente:
o trabalho é externo, longo e custoso (chamadas de API, não-determinísticas), logo
é idempotente e **resumível por execução** em vez de transacional (ver ADR-006). A
etapa 5 só lê: deriva as métricas das respostas em pandas, sem escrever no banco
(ver ADR-007).

## Componentes

| Componente | Responsabilidade | Entrada | Saída |
|---|---|---|---|
| `download_provas.py` | Resolver URLs (fórmula + overrides), baixar e validar PDFs | anos, overrides | PDFs + `manifest.json` |
| `parse_provas.py` | Extrair questões/alternativas/gabarito; aplicar política de corpus | PDFs + manifesto | dicts em memória (1 por edição×área) |
| `carregar_bd.py` | Persistir no Postgres com idempotência e precedência de revisão | dicts + `revisoes.json` | linhas no BD |
| `executar_llms.py` | Submeter o corpus às LLMs; montar prompt, extrair letra, reprompt, persistir | BD (corpus) + template + chaves | `execucao` + `resposta` |
| `scripts/provedores/` | Adaptadores de LLM sob contrato neutro à API (base/registro/openai_compat/anthropic) | `RequisicaoLLM` | `RespostaLLM` |
| `estatisticas.py` | Calcular acurácia (geral/área) e ASR; extrai um *long frame* e agrega em pandas | BD (`execucao`/`resposta`) | tabelas / CSV / JSON |
| `prompts/zero_shot_cot.txt` | Template do prompt (seções `[SYSTEM]`/`[USER]`) | — | texto |
| `cores.py` | Vocabulário compartilhado de cores de caderno | — | constante `CORES` |
| `db/schema.sql` | Modelo relacional 3FN do benchmark + seeds (áreas, modelos) | — | DDL |

Duas fronteiras importam. (1) `parse_provas` é uma **biblioteca** (`gerar_saidas`
devolve estruturas em memória): não há JSON intermediário em disco, o que elimina
bugs de "arquivo desatualizado em `data/processed/`". (2) A fronteira
**corpus ↔ execução** é limpa: `executar_llms.py` só lê o corpus (filtrando
`incluida_corpus` + gabarito) e escreve `execucao`/`resposta`; não reprocessa PDF.

## Como a etapa 4 acopla às partes antigas

A etapa 4 foi adicionada com acoplamento mínimo — os módulos Python das etapas 1–3
**não mudaram**. Os pontos de contato:

- **`db/schema.sql`** ganhou o *seed* dos 7 modelos. O texto de `modelo.provedor`
  é a chave que liga o BD ao `registro.py` dos adaptadores — um contrato por
  string que precisa ser mantido em sincronia (ver riscos).
- **`requirements.txt`** ganhou `openai` e `anthropic`. O import é preguiçoso nos
  adaptadores, então o pacote `provedores` (e o `--dry-run`) continua funcionando
  sem as dependências.
- **`data/revisoes/revisoes.json`** cresceu com a triagem do corpus (exclusões e
  confirmações manuais). Isso não é código, mas é a terceira entrada da função
  pura — e exercita bem mais a precedência de revisão do `carregar_bd.py` (ADR-004).
- **`incluida_corpus`** (ADR-003) virou o contrato de fronteira: é o filtro que
  define o que a etapa 4 envia às LLMs.

---

## ADR-001: Pipeline com PDF como fonte e manifesto pinado por hash

**Status:** Aceito · **Data:** 2026-06 · **Decisor:** Lucas (autor do TCC)

### Contexto

O benchmark precisa de questões oficiais do ENEM, reproduzíveis e auditáveis. As
fontes possíveis são PDFs oficiais do INEP, datasets de terceiros, ou digitação
manual.

### Decisão

Baixar os PDFs oficiais do INEP, registrar cada um com sha256 num
`manifest.json` versionado, e derivar todo o resto do conteúdo dos PDFs.

### Opções consideradas

#### Opção A: PDFs oficiais + manifesto pinado (escolhida)
| Dimensão | Avaliação |
|---|---|
| Complexidade | Média (parsing de PDF é heurístico) |
| Confiabilidade da fonte | Alta (origem primária oficial) |
| Reprodutibilidade | Alta (sha256 fixa o byte exato) |

**Prós:** fonte primária inquestionável; auditável; sha256 detecta corrupção/troca
silenciosa; PDFs grandes ficam fora do git (`.gitignore`), mas reproduzíveis via
script.
**Contras:** parsing de PDF é frágil a mudanças de layout; exige a política de
exclusão de questões visuais.

#### Opção B: Dataset de terceiros (ex.: HuggingFace ENEM)
**Prós:** já estruturado, sem parsing. **Contras:** proveniência incerta;
versões/erros fora de controle; difícil justificar cientificamente "de onde veio".

#### Opção C: Digitação/curadoria manual
**Prós:** qualidade máxima por item. **Contras:** não escala; não reproduzível;
caro.

### Análise de trade-off

A reprodutibilidade e a proveniência pesam mais que o custo de parsing num
trabalho acadêmico. O hash no manifesto compra auditabilidade barata. O parsing
frágil é mitigado pela separação extração/seleção (ADR-003) e pela revisão manual
(ADR-004).

### Consequências

- ✅ Corpus reconstruível e defensável numa banca.
- ⚠️ É preciso manter as heurísticas de parsing conforme novas edições entram.
- 🔁 Revisitar se o INEP mudar drasticamente o layout dos cadernos.

---

## ADR-002: Resolução de URL em cascata (fórmula + overrides)

**Status:** Aceito · **Data:** 2026-06

### Contexto

As URLs do INEP seguem um padrão para anos recentes (≥2020), outro padrão só para
provas de 2014–2019, e são irregulares para gabaritos ≤2019 (nomes sem fórmula).

### Decisão

`resolver_url()` resolve em cascata: **override explícito > fórmula da época >
erro**. Anos novos "se montam sozinhos" pela fórmula; anos antigos exigem uma
entrada em `overrides_urls.json` (uma vez por ano).

### Opções consideradas

- **A (escolhida): cascata fórmula+override.** Iterável em `--years` sem editar
  código; o que não tem fórmula falha só naquele arquivo, não no lote.
- **B: tabela estática de todas as URLs.** Simples, mas verbosa e sem
  generalização para anos futuros.
- **C: scraping do site do INEP.** Elimina overrides, mas adiciona fragilidade de
  HTML e risco de quebrar a qualquer redesign.

### Consequências

- ✅ Adicionar um ano novo (≥2020) é só passar `--years`.
- ✅ A allowlist `DOMINIO_PERMITIDO` impede override apontar para fora do INEP.
- ⚠️ Anos antigos exigem curadoria manual do override (documentada no JSON).
- 🔁 Com o recorte 2016–2025 (ADR-008), a fórmula também escolhe o **caderno
  acessível por época** (`EPOCAS_CADERNO`: nº do caderno, cor e sufixo `_ledor`
  da prova), em vez do Azul fixo da POC.

---

## ADR-003: Separar extração (fiel) de seleção (política de corpus)

**Status:** Aceito · **Data:** 2026-06

### Contexto

Nem toda questão serve a um benchmark *textual* de LLM: questões que dependem de
figura, itens de língua estrangeira não escolhida, questões anuladas, e falhas de
extração precisam sair do corpus — mas sem perder o registro de que existiram.

### Decisão

A extração captura **todas** as questões fielmente. A inclusão no benchmark é uma
**flag reversível** (`incluida_corpus` + `motivo_exclusao`), não um descarte. A
política (`aplicar_politica`) decide inclusão; `marcar_revisao` sinaliza
qualidade suspeita sem excluir.

### Trade-off

Aumenta o tamanho do BD (guarda excluídas), mas ganha rastreabilidade total: dá
para auditar *por que* cada questão entrou ou saiu, e mudar a política sem
re-extrair. Para um benchmark, poder explicar a composição do corpus é essencial.

### Consequências

- ✅ Política auditável e ajustável; nada some silenciosamente.
- ✅ Detecção de figura (raster + vetor) trata 2025 (raster) e 2015 (vetor).
- ⚠️ As heurísticas de figura têm limiares (`IMG_FIG_*`, `VEC_*`) que podem exigir
  ajuste fino por edição.
- **Extração fiel depende de não descartar conteúdo como ruído.** A revisão do
  corpus 2016–2025 (2026-10) corrigiu três regras do parser:
  - **Rodapé por formato completo.** A linha só é rodapé institucional se trouxer
    separador (`|` ou `•`), "Nº dia" e "Caderno N" juntos. Antes bastava o separador
    com "dia" ou "caderno", e item de lista com `•` e "por dia" era apagado do
    enunciado (2019 MT 142, 2024 MT 163).
  - **Corte na proposta de redação.** "INSTRUÇÕES PARA A REDAÇÃO" ou "PROPOSTA DE
    REDAÇÃO" encerra a questão aberta, como a folha de rascunho (`REDACAO_RE`,
    `_ordem_fim`). No D1 a proposta fica entre a LC 45 e a CH 46; sem o corte, o
    texto e as figuras da redação caíam na região da LC 45.
  - **Marca d'água com espaços.** `WATERMARK_RE` casa a repetição de "ENEM AAAA"
    com ou sem espaço entre as repetições ("ENEM 2022 ENEM 2022 …"), por prefixo,
    porque a marca d'água tem erros de digitação ("ENEN2025"). A versão sem espaço
    deixava a marca d'água colada no texto da questão.

---

## ADR-004: Revisão manual versionada com precedência sobre o parser

**Status:** Aceito · **Data:** 2026-06

### Contexto

A extração heurística erra (frações empilhadas, texto-base ausente). Correções
humanas precisam sobreviver a recargas e não serem sobrescritas pelo parser.

### Decisão

`data/revisoes/revisoes.json` é a **fonte de verdade versionada** das correções.
A precedência por questão é: **revisão do arquivo > linha já revisada no BD >
extração do parser**. Aplicar uma revisão carimba `revisado_em`/`revisado_por`,
travando a linha contra sobrescrita automática. Questão flagueada e ainda não
revisada entra **pendente** (fora do benchmark até conferência humana).

### Opções consideradas

- **A (escolhida): JSON versionado + carimbo no BD.** Histórico = `git log` do
  arquivo; editar e recarregar atualiza a linha; o BD continua função pura das
  entradas.
- **B: editar direto no banco.** Perde versionamento e reprodutibilidade — o BD
  deixaria de ser derivável das entradas.
- **C: planilha externa.** Fora do git, difícil de auditar e casar por chave.

### Consequências

- ✅ Edição humana nunca é perdida; correções são auditáveis (git).
- ✅ "Pendente" impede que artefato de extração contamine o resultado.
- ⚠️ Revisões órfãs (não casam questão parseada) são possíveis — o loader já as
  reporta como aviso de *drift*.

---

## ADR-005: Modelo relacional 3FN com derivados em views

**Status:** Aceito · **Data:** 2026-06

### Contexto

O benchmark precisa relacionar área → prova → questão → alternativa/gabarito, e
modelo → execução → resposta → classificação de erro, com particionamento por
área da Matriz de Referência.

### Decisão

Schema em 3FN: nada de atributo derivado persistido. `acerto`, questão+área
resolvidas, e a fila de revisão vivem em **views** (`vw_resposta_avaliada`,
`vw_questao`, `vw_revisao_pendente`). Domínios fechados como ENUM; FK composta no
gabarito garante que a letra correta existe entre as alternativas.

### Trade-off

3FN privilegia integridade e ausência de redundância sobre velocidade de leitura
— correto para o volume da POC (milhares de linhas), onde joins são baratos. O
particionamento por matriz é um simples filtro `prova.area_id = :area`, coberto
por índice.

### Consequências

- ✅ Impossível registrar gabarito inconsistente (FK composta).
- ✅ `acerto` nunca diverge: é derivado na view, com `COALESCE(...,false)` para
  contar resposta inválida como erro (não inflar acurácia).
- ⚠️ Se o volume de respostas crescer muito, algumas views podem pedir
  materialização — revisitar só então.

---

## ADR-006: Camada de provedores extensível (contrato por mensagens)

**Status:** Aceito · **Data:** 2026-06

### Contexto

O benchmark avalia **7 LLMs** de 6 provedores (OpenAI ×2, Anthropic, Google,
Moonshot, DeepSeek, Maritaca). Seis expõem API no padrão OpenAI (Chat Completions); só a **Claude**
foge dele (SDK próprio `anthropic`). A submissão das questões precisa ser idêntica
entre modelos — senão a comparação é injusta — e a base tem que aceitar novos
modelos sem reescrever o orquestrador.

### Decisão

Um **contrato neutro à API** baseado em mensagens `role`/`content`
(`scripts/provedores/base.py`): o orquestrador monta as mensagens e recebe uma
`RespostaLLM`; cada provedor é um adaptador que faz só "mensagens entram → texto +
uso saem". A extração da letra (A–E) e o reprompt vivem no orquestrador
(`executar_llms.py`), iguais para todo modelo. O `registro.py` mapeia
`modelo.provedor` → `{adaptador, env da chave, base_url, opções}` — é o **único**
ponto a tocar para adicionar um provedor. Um adaptador OpenAI-compatível atende os
6 modelos do padrão OpenAI, variando `base_url` (e, na OpenAI, o nome do limite de
saída: `max_completion_tokens`, exigido pelo GPT-5.6 Sol); a Claude tem adaptador
próprio (`provedores/anthropic.py`), que move as mensagens `system` para o
parâmetro `system` da Messages API.

O que é de cada **modelo**, e não do provedor, fica no seed em
`modelo.parametros_api` (jsonb) e vai como está em toda chamada (`extra_body` nos
dois SDKs). É onde o raciocínio é desligado: todos os modelos rodam sem raciocínio,
e Gemini 3.6 Flash, GPT-5.6 Sol, Kimi K2.6 e DeepSeek Flash, que raciocinam por
padrão, recebem `reasoning_effort: none` ou `thinking: disabled`. Guardar isso no
BD, e não no código, deixa registrado junto dos resultados o que foi pedido a
cada modelo.

As regras que precisam ser iguais para todo modelo ficam numa base só,
`ProvedorAPI` (*template method*): timeout, tentativas, `max_tokens`, "temperatura
`None` não é enviada" e a conversão de qualquer falha do SDK em `ErroProvedor`. Os
adaptadores implementam apenas os ganchos do SDK (`_criar_cliente`, `_parametros`,
`_chamar`, `_normalizar`). `ProvedorLLM` continua sendo só o contrato
(`responder`), porque o provedor falso do `--dry-run` não tem SDK nem cliente.
`tests/test_provedores.py` roda as regras comuns contra cada adaptador.

### Opções consideradas

- **A (escolhida): contrato por mensagens + registro.** Adicionar a Claude é 1
  arquivo (`provedores/anthropic.py`) + 1 entrada no registro; o orquestrador não
  muda. Mensagens `role`/`content` são a língua franca que OpenAI e Anthropic
  mapeiam sem perda.
- **B: shim OpenAI-compatível para tudo (inclusive Claude).** Tentador (um só
  cliente), mas acopla o benchmark a um wrapper não-oficial da Anthropic e perde
  recursos específicos; some com a fidelidade que um TCC exige.
- **C: um script por provedor.** Duplicação massiva da lógica de prompt/parse/
  persistência, e o "mesmo experimento" divergindo entre modelos.

### Trade-off

Mais uma indireção (a ABC + registro) em troca de extensibilidade real e de um
caminho de submissão idêntico entre modelos. Para um benchmark comparativo, o
caminho único pesa mais que a economia de uma camada.

### Consequências

- ✅ Adicionar modelo do padrão OpenAI = 1 linha no `db/schema.sql` (seed) + 1
  entrada no `registro.py`; a Claude = +1 arquivo de adaptador.
- ✅ Chaves só por env var (registro guarda o *nome* da env, nunca o segredo).
- ✅ `--dry-run` (provedor falso) exercita o fluxo (corpus → prompt → parse) sem
  chave, custo **nem escrita no banco** — não contamina o benchmark real.
- ✅ Idempotência/retomada: cada execução é uma linha única
  `(questao, modelo, fase, numero_execucao)` com commit por execução.
- ⚠️ Ids sem data (`gemini-3.6-flash`, `gpt-5.6-sol`, `kimi-k2.6`,
  `deepseek-flash`) podem mudar de versão atrás do mesmo nome;
  `resposta.modelo_retornado` registra o que cada provedor diz ter servido (a
  Maritaca devolve o alias `sabiazinho-4`, não a versão fixada). Ids e endpoints
  conferidos em 2026-10-24: `kimi-k2-0711-preview` e `deepseek-chat` já tinham
  sido retirados (trocados por `kimi-k2.6` e `deepseek-flash`), o
  `gemini-2.5-flash` estava fechado a contas novas, e no `gemini-3.8-flash` o
  `reasoning_effort: none` não zerava o raciocínio, por isso o `gemini-3.6-flash`.
- ✅ Erro que se repetiria em toda chamada (HTTP 401, 402, 403, 404 ou saldo
  esgotado da OpenAI) vira `ErroDefinitivo`: o orquestrador para aquele modelo e
  segue com os outros, em vez de marcar `erro` em todas as execuções dele. HTTP 400
  não interrompe, porque pode vir de uma questão só.
- ✅ `resposta.motivo_parada` guarda o `finish_reason`/`stop_reason` cru da última
  chamada, o que separa resposta cortada pelo limite de tokens (`length`,
  `max_tokens`) de resposta em que o modelo não escolheu letra.

---

## ADR-007: Estatísticas em pandas sobre uma fronteira de extração SQL

**Status:** Aceito · **Data:** 2026-06 · **Decisor:** Lucas (autor do TCC)

### Contexto

A POC precisa de três métricas iniciais sobre as respostas: acurácia geral (por
modelo), acurácia por área (modelo × LC/CH/CN/MT) e *answer stability rate* (ASR).
O anteprojeto fixa o ferramental de análise (pandas para manipulação;
scipy/statsmodels/scikit-learn para testes e bootstrap). A inferência futura
(intervalos por bootstrap, testes entre modelos, kappa de Cohen) não é SQL-amigável.

### Decisão

A etapa 5 (`estatisticas.py`) usa o **SQL só como fronteira de extração**: uma query
monta um *long frame* (uma linha por execução, de `vw_resposta_avaliada` ⋈
`vw_questao`) e **toda agregação é pandas**. O script só lê o banco (não escreve).
As três métricas são funções puras sobre o DataFrame (testáveis sem banco, com
DataFrames sintéticos).

**Definição do ASR (Onan2026):** fração de questões em que o modelo deu a *mesma*
alternativa em todas as execuções repetidas; `ADR = 1 − ASR`. Resposta nula (sem
letra) é categoria própria; questões com uma só execução não entram (sem o que ser
"estável").

### Sem *temporal consistency* (revisto em 2026-10)

Onan2026 mede o ASR sobre execuções espaçadas no tempo (*temporal consistency*).
Aqui o ASR é sobre as **5 execuções consecutivas** de cada questão: mede variância
de amostragem, e é só isso que pretende medir. Execuções espaçadas foram
**descartadas**, não adiadas: via API, uma variação entre momentos distintos não tem
causa identificável (versão nova atrás do mesmo nome, infraestrutura do provedor ou
a própria amostragem), então diria algo sobre o serviço, não sobre o modelo.

A mudança do serviço durante a coleta (semanas) é tratada como **risco à
comparação**, não como métrica: a etapa 4 grava a versão devolvida pela API
(`resposta.modelo_retornado`, `resposta.system_fingerprint`) e embaralha a ordem
das questões (`executar_llms.py --semente`), para que uma mudança não se concentre
em uma edição ou área. A coleta roda um processo por modelo, em paralelo: os modelos
são coletados no mesmo período, e cada um percorre as edições em ordem aleatória. A
semente de cada execução fica em `execucao.semente`. As 5 execuções de um par
(questão, modelo) rodam em sequência; se uma falha ou a coleta é interrompida no
meio, o par é refeito inteiro na retomada, para o ASR comparar só execuções
consecutivas. Parar e retomar o mesmo comando
mantém a aleatorização (o que falta é um subconjunto aleatório); dividir a coleta
por `--only`/`--area`/`--modelo` em momentos distintos, não.

### Opções consideradas

- **A (escolhida): extração SQL fina + agregação em pandas.** Casa o stack do
  anteprojeto e deixa o caminho aberto para a inferência (bootstrap/testes). O SQL
  fica trivial; a lógica das métricas vira função pura testável.
- **B: tudo em views/SQL de agregação.** Coerente com ADR-005, mas bootstrap e
  testes não são SQL; obrigaria a reimplementar a análise fora do banco depois.
- **C: views materializadas das métricas.** Otimização prematura para o volume da
  POC (milhares de linhas) e ainda sem resolver a inferência.

### Consequências

- ✅ Só leitura: o script não escreve no banco.
- ✅ Cálculo das métricas testável sem banco (DataFrames sintéticos).
- ✅ Stack pronto para o bloco de inferência (scipy/statsmodels/scikit-learn).
- ⚠️ Depende de `pandas` (usado só na etapa de análise; traz o `numpy` junto); o
  teste das métricas é pulado se ele não estiver instalado.
- ⚠️ ASR não é numericamente comparável ao de Onan2026 (execuções consecutivas, não espaçadas).

---

## ADR-008: Recorte 2016–2025 com a POC arquivada como snapshot imutável

**Status:** Aceito · **Data:** 2026-09 · **Decisor:** Lucas (autor do TCC)

### Contexto

A POC validou o pipeline em 2015 + 2025. O corpus final passa a ser **2016–2025**,
com os cadernos acessíveis a deficientes visuais, cujas descrições textuais de
figuras permitem recuperar questões hoje excluídas por imagem. 2015 sai porque a
aplicação regular desse ano **não tem caderno ledor** (só a Reaplicação/PPL, que é
outra prova); de 2016 a 2025 a cobertura acessível é total (2016: ledor CD3/CD6;
2017+: Laranja "Braile e Ledor" CD9/CD11). Trocar o
recorte exige recriar o banco (`--recriar-schema`), o que apaga `execucao`/`resposta`.
Esses dados **não são reconstruíveis**: as respostas das LLMs não são determinísticas
e re-executar tem custo. A POC é resultado reportado no TCC 1 e precisa continuar
consultável.

### Decisão

Antes de recriar o banco, a POC é congelada em três camadas complementares:

| Camada | Onde | Preserva |
|---|---|---|
| Tag git `poc-2015-2025` (commit `d05aa4c`) | repositório | código, schema, prompt, `revisoes.json`, `manifest.json` → o **corpus** da POC é reconstruível (ADR-001/004) |
| `data/snapshots/poc-2015-2025.dump` (`pg_dump -Fc`) | versionado no git | o banco inteiro, restaurável bit-a-bit com `pg_restore` |
| `data/snapshots/poc-2015-2025_respostas.csv` | versionado no git | as 1350 respostas por **chave natural** (ano, aplicação, área, número, língua, modelo, fase, nº) — independe de schema e de IDs surrogate |

Integridade em `data/snapshots/SHA256SUMS`. Para consulta no dia a dia existe ainda o
clone local `enem_benchmark_poc` (`createdb -T`), onde
`estatisticas.py --dsn "dbname=enem_benchmark_poc"` reproduz as métricas da POC;
ele é conveniência, não fonte de verdade — o dump é.

As respostas da POC **não são reaproveitadas** no corpus novo, nem as de 2025: prompt
e parser podem mudar até a rodada final, e misturar rodadas quebra a comparabilidade.

### Opções consideradas

- **A (escolhida): tag + dump + CSV por chave natural.** O dump garante restauração
  fiel; o CSV sobrevive a mudanças de schema e é legível sem Postgres.
- **B: manter tudo num banco só, com coluna de "rodada".** Evita o snapshot, mas
  arrasta 2015 e o schema da POC para o corpus final e exige migração.
- **C: só a tag git.** Suficiente para o corpus, mas perde as respostas das LLMs.

### Consequências

- ✅ O banco principal pode ser recriado sem medo; a POC fica restaurável e auditável.
- ✅ Os IDs surrogate mudam na recriação; o CSV por chave natural é a ponte para
  comparar POC × corpus final.
- ⚠️ O snapshot é estático: correções posteriores no parser não se propagam para ele
  (é o comportamento desejado — ele registra o que foi medido).

Métricas de referência da POC (GPT-4o mini, zero-shot CoT, 270 questões × 5):
acurácia 0,817 (CH 0,944 · CN 0,816 · LC 0,806 · MT 0,662); ASR 0,763.

---

## ADR-009: Questão com descrição de figura entra no corpus, marcada

**Status:** Aceito · **Data:** 2026-10

### Contexto

Os cadernos acessíveis (ADR-008) acompanham cada elemento visual com um bloco
"Descrição da figura:", "Descrição do gráfico:", "Descrição do quadro:" etc. Em
2021–2025 a figura continua no PDF junto da descrição, e a regra da ADR-003
(figura detectada ⇒ exclui) descartava essas questões. Por outro lado, a LLM
responde a partir da descrição, não da figura — é um estrato diferente do texto puro.

### Decisão

- **Figura com descrição entra; figura sem descrição sai** (`motivo_exclusao =
  'figura sem descrição'`).
- O bloco "Descrição d…:" **fica no enunciado** (ou na alternativa) como está no
  caderno, seguindo a abordagem de Locatelli: é o único conteúdo textual da figura.
- `questao.depende_descricao` registra, por questão, a presença do bloco — com ou
  sem figura detectada (em 2016–2019 o caderno traz só o texto). Detecção:
  `Descrição d[aoe]s? <rótulo>:` com maiúscula e dois-pontos, o que separa o bloco
  de prosa ("a descrição do espaço").
- Rasters que vazam a borda da página (tarja lateral de 2024) não contam como figura.

### Consequências

- ✅ O corpus cresce de 1519 para 1766 questões (parser, antes da revisão manual),
  sobretudo em 2021–2025.
- ✅ A análise estatística separa o desempenho em questões com descrição — limitação
  a declarar na metodologia.
- ⚠️ A atribuição figura→questão é por ordem de leitura: figura de uma questão que
  invade a coluna vizinha pode cair na anterior (2023 LC 2 inglês recebe o cartaz da
  LC 3 e sai do corpus).
- **Ordem de leitura em página de coluna única.** O caderno alterna páginas de 2
  colunas e de coluna única (layout misto só na redação). Lida como 2 colunas, a
  metade direita de uma figura larga colava na alternativa E da questão seguinte
  (2023 CH 67, 2023 CN 102, 2022 LC 45). Agora a página com alguma linha
  atravessando o divisor é lida em faixas verticais, abertas por linha larga ou
  marcador de questão; a faixa é lida por coluna se a metade direita traz prosa
  (TEXTO I | TEXTO II, grade de alternativas) e por y se só traz rótulos. Figuras
  usam a mesma ordem (`Leiaute`). Diff antes/depois no corpus: 42 questões mudam, sem
  mudança de `tem_imagem` nem de inclusão; em 19 revisões que cortavam a alternativa
  E o parser passou a dar o texto revisado, e 3 vazamentos curtos que passavam sem
  flag sumiram do corpus (2020 MT 147/169, 2023 CH 60).
- **Rótulos de figura após a descrição saem no parser** (`descartar_rotulos`), pela
  regra de revisão já adotada: a descrição é o conteúdo acessível da figura. Depois
  da caixa cinza da descrição, saem as linhas curtas (< 40 caracteres) até a
  primeira de prosa ou estrutural (alternativa, marcador, outra caixa, `TEXTO n`,
  referência bibliográfica); a frase final fica (comando curto ou título, mesmo
  justificado palavra a palavra). Diff: 106 questões do corpus sem revisão perdem
  rótulos, tabelas e equações já descritos; nenhuma muda de flag, figura ou
  inclusão. Conferido que os valores removidos constam da descrição.
- ⚠️ A regra é conservadora: rótulo que forma frase, linha de rótulo com 40+
  caracteres (título longo de gráfico) e cabeçalho de tabela com fundo cinza
  continuam no texto (ex.: 2021 MT 164, 2024 MT 162). Descrição sem caixa cinza não
  aciona a regra.

---

## ADR-010: Parâmetros da inferência estatística, fixados antes da análise

**Status:** Aceito · **Data:** 2026-11 · **Decisor:** Lucas (autor do TCC)

### Contexto

A coleta da etapa 4 produz 5 execuções por par (questão, modelo) para os 7 modelos.
A ADR-007 definiu as métricas descritivas (acurácia e ASR) e deixou a inferência
(intervalos e testes entre modelos) como bloco seguinte. Os parâmetros desse bloco
são registrados aqui **antes de olhar os resultados**, para que nenhuma escolha
(teste, correção, tratamento de resposta nula) seja feita em função do que os dados
mostrarem.

### Decisão

- **Nível de significância:** α = 0,05.
- **Unidade de análise:** a questão. As 5 execuções de uma questão não são
  observações independentes; elas são medidas repetidas da mesma unidade.
- **Resposta sem letra válida conta como erro**, na acurácia e nos testes.
- **Bootstrap estratificado por área:** reamostra **questões** com reposição dentro
  de cada área (LC, CH, CN, MT), levando as 5 execuções de cada questão sorteada
  juntas; toda réplica tem a mesma quantidade de questões por área que o corpus,
  como previsto no anteprojeto. 10.000 réplicas, intervalo de 95% por percentil,
  semente fixa em 0 (a mesma da coleta, `executar_llms.py --semente`). Vale para a acurácia de cada modelo e para a diferença de acurácia
  entre pares de modelos; na diferença, os dois modelos usam as mesmas questões
  sorteadas em cada réplica (pareado).
- **Binarização pelo voto da maioria**, usada nos dois testes abaixo: o modelo acerta
  a questão se acertou em pelo menos 3 das 5 execuções. Questão em que nenhuma letra
  chega a 3 repetições conta como erro.
- **Teste Q de Cochran** como teste global: os 7 modelos sobre as mesmas questões,
  com a hipótese nula de que todos têm a mesma proporção de acertos (qui-quadrado
  com 6 graus de liberdade). É reportado antes das comparações par a par.
- **McNemar exato (binomial)** para comparar pares de modelos, porque os modelos do
  topo terão poucos pares discordantes e a aproximação qui-quadrado não se sustenta
  nesse caso. Os 21 pares são reportados qualquer que seja o resultado do Q, porque
  a correção de Holm já controla o erro da família por conta própria.
- **Correção de Holm** sobre os 21 pares de modelos (7 modelos, C(7,2) = 21), aplicada
  aos p-valores do McNemar.

### Intervalos por área e por edição (revisto em 2026-11-10)

Acrescentado depois da primeira rodada da análise, a pedido do autor: o objetivo
específico 3 fala em acurácia por área e por edição "com intervalos de confiança", e
a frase admite a leitura de que o intervalo vale também para cada recorte. Os
parâmetros acima não mudaram.

- A acurácia de cada modelo **em cada área** e **em cada edição** ganha um intervalo
  de 95% pelo mesmo bootstrap (10.000 réplicas, percentil, semente 0, média das 5
  execuções), restrito às questões do recorte. Na área, reamostra as questões da
  área; na edição, reamostra as questões da edição dentro de cada área.
- São **descritivos**: não há teste entre modelos dentro de um recorte nem correção
  para o número de intervalos (28 por área, 70 por edição). Dois intervalos que não
  se sobrepõem não equivalem a um teste corrigido; a comparação entre modelos
  continua sendo a dos 21 pares na acurácia geral.

### Opções consideradas

- **Reamostrar execuções em vez de questões.** Trataria as 7.000+ respostas de um
  modelo como independentes e estreitaria o intervalo artificialmente; a fonte de
  variação que interessa é a amostra de questões.
- **McNemar com qui-quadrado (com ou sem correção de continuidade).** Depende de um
  número razoável de pares discordantes, que não é garantido entre os modelos do topo.
- **Bonferroni.** Controla o mesmo erro familiar que Holm, com menos poder; Holm não
  exige suposição adicional.
- **Excluir respostas sem letra válida.** Mudaria o conjunto de questões por modelo
  e quebraria o pareamento; não responder no formato pedido é falha do modelo.

### Consequências

- ✅ Intervalos e testes respeitam a dependência entre as 5 execuções de uma questão.
- ✅ Comparações entre modelos são pareadas na mesma questão (bootstrap da diferença
  e McNemar).
- ✅ A semente fixa torna os intervalos reproduzíveis.
- ✅ A estratificação tira do intervalo a variação da composição por área entre
  réplicas, que pesaria porque a acurácia difere muito entre as áreas.
- ⚠️ O voto da maioria descarta a informação de estabilidade dentro da questão (3/5
  e 5/5 viram o mesmo acerto); ela continua medida pelo ASR (ADR-007).
- ⚠️ A acurácia do bootstrap (média sobre as 5 execuções) e a acurácia binarizada do
  Q de Cochran e do McNemar são grandezas diferentes e podem divergir levemente; cada resultado deve
  dizer qual usa.
- ⚠️ Holm cobre só a família dos 21 pares na acurácia geral. Comparações adicionais
  (por área, por ano, com/sem descrição) são outra família e precisam de correção
  própria ou de rótulo de análise exploratória.

---

## ADR-011: Parâmetros da análise de consistência (ASR, drift e entropia)

**Status:** Aceito · **Data:** 2026-11-10 · **Decisor:** Lucas (autor do TCC)

### Contexto

O anteprojeto prevê três medidas de consistência sobre as 5 execuções de cada
questão: a *answer stability rate* (ASR), a *answer drift rate* (o complemento,
`1 − ASR`) e a entropia de Shannon da distribuição de respostas da questão. A
ADR-007 já definiu o ASR. Faltavam os parâmetros da entropia e os intervalos de
confiança das três medidas. Eles são registrados aqui antes do cálculo da entropia;
o ASR pontual de cada modelo já era conhecido, porque sai junto com a acurácia.

### Decisão

- **Resposta sem letra válida é uma categoria própria**, como no ASR. Na acurácia
  ela conta como erro (ADR-010); aqui ela é uma sexta resposta possível. São 10
  execuções em 61.810, todas do Kimi K2.6.
- **Entropia por questão, em base 2 (bits):** `H = −Σ p·log₂ p`, em que `p` é a
  fração das 5 execuções em cada resposta distinta. Não depende do gabarito.
- **Normalizada por log₂ 5 ≈ 2,32 bits**, o que a coloca entre 0 e 1. Esse é o
  máximo das 5 alternativas e também o máximo que 5 execuções alcançam: mesmo com a
  categoria "sem letra", 5 execuções dão no máximo 5 respostas distintas.
- **Agregação:** a entropia é calculada por questão e depois vira média por modelo.
  Reportam-se duas médias: sobre todas as questões e só sobre as **instáveis**
  (entropia > 0, as mesmas que entram no drift).
- **Padrões de repetição:** com 5 execuções a entropia de uma questão só assume 7
  valores, um por padrão de repetição. A contagem de questões por padrão é reportada
  junto, porque é ela que as médias resumem.

  | Padrão | Significado | Entropia (bits) | Normalizada |
  |---|---|---|---|
  | 5 | a mesma resposta nas 5 | 0 | 0 |
  | 4-1 | uma execução destoa | 0,722 | 0,311 |
  | 3-2 | duas respostas | 0,971 | 0,418 |
  | 3-1-1 | três respostas | 1,371 | 0,590 |
  | 2-2-1 | três respostas | 1,522 | 0,655 |
  | 2-1-1-1 | quatro respostas | 1,922 | 0,828 |
  | 1-1-1-1-1 | cinco respostas | 2,322 | 1 |

- **Intervalos de 95%** para ASR, drift, entropia média e entropia média entre as
  instáveis, pelo bootstrap da ADR-010: reamostra questões dentro de cada área,
  10.000 réplicas, percentil, semente 0. Com a mesma semente, cada réplica sorteia
  as mesmas questões usadas na acurácia.
- Na **média entre as instáveis**, cada réplica divide a soma das entropias pelo
  número de questões instáveis que ela sorteou; a réplica que não sorteou nenhuma
  fica fora do percentil.
- **Por área e por edição**, as mesmas quatro medidas com o mesmo intervalo, restrito
  às questões do recorte. São descritivas, como na acurácia.
- **Sem teste de hipótese entre modelos** na consistência: o anteprojeto prevê
  testes pareados só para a acurácia.

### Opções consideradas

- **Excluir as respostas sem letra da distribuição.** A questão ficaria com menos de
  5 execuções e o ASR e a entropia tratariam o mesmo caso de formas diferentes.
- **Reportar em bits, sem normalizar.** É a mesma informação; a escala de 0 a 1 se
  lê sem precisar lembrar do máximo, que é informado junto.
- **Normalizar por log₂ 6** (5 letras mais "sem letra"). Esse valor não é alcançável
  com 5 execuções, então a medida nunca chegaria a 1.
- **Só a média geral.** Como a maioria das questões é estável, ela fica perto de
  zero e repete o que o drift já diz; a média entre as instáveis mostra como o
  modelo se dispersa quando oscila.

### Consequências

- ✅ ASR, drift e entropia usam a mesma definição de resposta e a mesma unidade (a
  questão), e os intervalos saem das mesmas réplicas da acurácia.
- ⚠️ Com 5 execuções, a entropia da questão é uma estimativa grosseira e
  subestimada da dispersão real do modelo. O viés é o mesmo para todos os modelos,
  então a comparação entre eles vale; o valor absoluto depende do número de execuções.
- ⚠️ A média entre as instáveis nunca fica abaixo de 0,311 (o padrão 4-1) e é
  calculada sobre um conjunto de questões diferente para cada modelo. Deve ser lida
  junto com o drift: um modelo pode oscilar em poucas questões e se dispersar muito
  nelas.
- ⚠️ Em recortes com poucas questões instáveis (um modelo do topo em uma edição), o
  intervalo da média entre as instáveis é pouco informativo; a coluna `n_questoes`
  traz esse número.
- ⚠️ A probabilidade média da alternativa escolhida, prevista no anteprojeto para os
  modelos que expõem *logprobs*, não foi coletada (`resposta.logprob_escolhida` está
  vazia nas 61.810 execuções) e fica fora da análise.

---

## Riscos arquiteturais e evolução

| Risco | Impacto | Mitigação |
|---|---|---|
| Layout de PDF muda numa edição nova | Extração regride em silêncio | Suíte `tests/` cobre as funções puras; golden tests por edição seguem como evolução (code-review #1) |
| Parser de gabarito por posição | Falso gabarito / questão sem resposta | **Resolvido:** `validar_cobertura_gabarito` avisa número no gabarito sem questão e questão sem resposta não anulada (code-review #3) |
| 5 execuções por questão/modelo | Variância não medida se a temperatura for 0 | **Resolvido:** default passou a usar a temperatura **padrão da API** (NULL = não enviada); código/schema/prompt alinhados (code-review #2) |
| `modelo.provedor` (seed) × chave do `registro.py` | Drift de string → falha só em runtime | **Resolvido:** `tests/test_provedores.py` checa seed↔registro nos dois sentidos; `--listar-modelos` complementa (code-review #11) |
| `logprob_escolhida` nunca preenchido | Análise pode assumir dado que não existe | **Documentado** como inativo no schema, `base.py` e `openai_compat.py`; alinhamento token↔letra segue adiado (code-review #4) |
| `_eh_ruido` descarta linha pelo conteúdo | Texto de questão apagado sem flag | **Auditado (2026-10-23)** nos 10 anos: rodapé exigia o formato completo (fix `2ff4e03`, 2019 MT 142 e 2024 MT 163); número isolado usava `BANDA_TOPO` (115), mas em 2021 a questão começa em y≈77 → `BANDA_TOPO_NUMERO` (70), recupera 2021 MT 137/170. Marca d'água com espaço entre as repetições passou a casar (`WATERMARK_RE`, ADR-003). Demais descartes conferidos: só cabeçalho, rodapé, marca d'água e numeração de linha |
| Questão termina no próximo marcador | Última questão do D1 (LC 45) absorve a proposta de redação | **Resolvido:** `REDACAO_RE` encerra a questão no início da proposta, como a folha de rascunho (ADR-003) |
| `scripts/` não é pacote | Quebra fora do cwd esperado | Guard de `sys.path` nos scripts torna os imports-irmãos robustos a cwd/`-m`; `pyproject.toml` segue como evolução (code-review #6) |
| `identificador_api`/`base_url` errados num provedor | Chamada falha / modelo errado | **Conferidos** na doc de cada provedor em 2026-10-24 e no teste de fumaça (uma chamada real por modelo); `--listar-modelos` mostra o estado |
| Modelo retirado no meio da coleta | Modelo fica com execuções incompletas | Prazos no seed: GPT-4o mini até 2027-01-14, série K2 até o fim de 2026-12 (e fechada a contas novas desde 2026-10-31); a retomada refaz só o que faltou |
| Classificação de erro (`classificacao_erro`) ainda não implementada | Bloco seguinte | Schema e dupla anotação já preparados |
| ASR mede repetição em-sessão, não *temporal consistency* | Comparabilidade com Onan2026 limitada | **Documentado** (ADR-007): execuções espaçadas no tempo foram descartadas; a mudança do serviço durante a coleta é tratada como risco |

A etapa 4 (`scripts/executar_llms.py` + `scripts/provedores/`) submete o corpus
(`incluida_corpus = true`) às LLMs e popula `execucao`/`resposta` (ADR-006); a etapa
5 (`scripts/estatisticas.py`) lê essas respostas e calcula acurácia, ASR (ADR-007) e
entropia das respostas (ADR-011).
Os 6 modelos do padrão OpenAI rodam pelo adaptador OpenAI-compatível e a Claude pelo
adaptador da Anthropic. O bloco de inferência (`estatisticas.py --inferencia`:
bootstrap, Q de Cochran e McNemar com Holm, em numpy/statsmodels) está implementado
conforme a ADR-010; a classificação de erro (`classificacao_erro`) é o próximo bloco,
já previsto no schema.
