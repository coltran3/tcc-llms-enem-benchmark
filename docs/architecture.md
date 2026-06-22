# Arquitetura — POC do Benchmark de LLMs no ENEM

Avaliação da arquitetura do pipeline e registro das decisões de design (ADRs) que
a sustentam. Acompanha o `code-review.md`.

## Visão geral

A POC é um pipeline ETL de três etapas que transforma PDFs oficiais do INEP num
corpus de questões em Postgres, pronto para servir de base a um benchmark de LLMs.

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
                               ▲                                  ▲
                               │                                  │
                       data/revisoes/revisoes.json ───────────────┘
                         (revisões manuais versionadas)
```

Princípio central: **o banco é uma função pura de `(PDFs, código do parser,
revisões)`**. Toda entrada é versionada ou pinada por hash, e a etapa de carga é
idempotente e terminal. Isso torna o corpus reconstruível bit-a-bit — requisito
de reprodutibilidade de um trabalho científico.

## Componentes

| Componente | Responsabilidade | Entrada | Saída |
|---|---|---|---|
| `download_provas.py` | Resolver URLs (fórmula + overrides), baixar e validar PDFs | anos, overrides | PDFs + `manifest.json` |
| `parse_provas.py` | Extrair questões/alternativas/gabarito; aplicar política de corpus | PDFs + manifesto | dicts em memória (1 por edição×área) |
| `carregar_bd.py` | Persistir no Postgres com idempotência e precedência de revisão | dicts + `revisoes.json` | linhas no BD |
| `cores.py` | Vocabulário compartilhado de cores de caderno | — | constante `CORES` |
| `db/schema.sql` | Modelo relacional 3FN do benchmark | — | DDL |

A fronteira mais importante é entre `parse_provas` e `carregar_bd`:
`parse_provas` é uma **biblioteca** (`gerar_saidas` devolve estruturas em
memória), não um produtor de arquivos. Não há JSON intermediário em disco — o
loader consome o parser diretamente. Isso elimina uma classe inteira de bugs de
"arquivo desatualizado em `data/processed/`".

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

O benchmark avalia **6 LLMs** (OpenAI, Anthropic, Google, Moonshot, DeepSeek,
Maritaca). Cinco expõem API no padrão OpenAI (Chat Completions); só a **Claude**
foge dele (SDK próprio `anthropic`). A submissão das questões precisa ser idêntica
entre modelos — senão a comparação é injusta — e a base tem que aceitar novos
modelos sem reescrever o orquestrador.

### Decisão

Um **contrato neutro à API** baseado em mensagens `role`/`content`
(`scripts/provedores/base.py`): o orquestrador monta as mensagens e recebe uma
`RespostaLLM`; cada provedor é um adaptador que faz só "mensagens entram → texto +
uso saem". A extração da letra (A–E) e o reprompt vivem no orquestrador
(`executar_llms.py`), iguais para todo modelo. O `registro.py` mapeia
`modelo.provedor` → `{adaptador, env da chave, base_url}` — é o **único** ponto a
tocar para adicionar uma LLM. Hoje há um adaptador OpenAI-compatível que, variando
só `base_url`, atende os 5 modelos do padrão OpenAI; a Claude é o único adaptador
adiado.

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
- ✅ `--dry-run` (provedor falso) exercita todo o fluxo sem chave nem custo.
- ✅ Idempotência/retomada: cada execução é uma linha única
  `(questao, modelo, fase, numero_execucao)` com commit por execução.
- ⚠️ `identificador_api`/`base_url` dos provedores não-OpenAI precisam ser
  conferidos na doc de cada um antes de rodadas reais.

---

## Riscos arquiteturais e evolução

| Risco | Impacto | Mitigação |
|---|---|---|
| Layout de PDF muda numa edição nova | Extração regride em silêncio | Golden tests por edição (ver code-review #1) |
| Parser de gabarito por posição | Falso gabarito / questão sem resposta | Validar faixas gabarito × prova (code-review #2) |
| `scripts/` não é pacote | Quebra fora do cwd esperado | Empacotar com `pyproject.toml` |
| `identificador_api`/`base_url` errados num provedor | Chamada falha / modelo errado | Seed conferível no schema; `--dry-run` não depende deles; `--listar-modelos` mostra o estado |
| Classificação de erro (`classificacao_erro`) ainda não implementada | Bloco seguinte | Schema e dupla anotação já preparados |

A etapa 4 (`scripts/executar_llms.py` + `scripts/provedores/`) já submete o corpus
(`incluida_corpus = true`) às LLMs e popula `execucao`/`resposta` (ver ADR-006).
Os 5 modelos do padrão OpenAI rodam pelo adaptador OpenAI-compatível; o adaptador
da Claude e a classificação de erro (`classificacao_erro`) são os próximos blocos,
ambos já modelados no schema e abertos sem retrabalho.
