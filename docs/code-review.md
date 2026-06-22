# Code Review — POC do Benchmark de LLMs no ENEM

Revisão dos quatro scripts Python (`download_provas.py`, `parse_provas.py`,
`carregar_bd.py`, `cores.py`) e do `db/schema.sql`. Lente: segurança, correção,
performance e manutenibilidade. Estado revisado: commit `a706571`.

## Resumo

POC madura e bem pensada para uma prova de conceito acadêmica. O pipeline é
coeso, idempotente e prioriza reprodutibilidade (sha256 pinado, manifesto
versionado, BD como função pura das entradas). A qualidade do código está acima
do habitual em POC de TCC: nomes claros, fronteiras de responsabilidade bem
definidas e tratamento de erro consistente (registra e segue, sem abortar o
lote). Os pontos de atenção são poucos e nenhum é bloqueante: ausência total de
testes automatizados, fragilidade no parser de gabarito, e algumas duplicações
de utilitários entre módulos.

**Veredito:** Aprovar com ressalvas — endereçar testes e a robustez do parser de
gabarito antes de escalar o corpus para além dos 2 anos da POC.

## Pontos fortes

- **Reprodutibilidade levada a sério.** PDFs pinados por sha256 no `manifest.json`,
  BD descrito como função pura de `(PDFs, código, revisões)`, escrita atômica de
  JSON (`.tmp` + `replace`) e de PDF (`.part` + `replace`). Difícil corromper
  estado por interrupção.
- **Allowlist de domínio no download** (`DOMINIO_PERMITIDO`) é uma boa mitigação
  de SSRF/origem: um override não pode acidentalmente apontar para outro host.
- **SQL 100% parametrizado** em `carregar_bd.py`; o único `.format()` injeta uma
  constante interna (`guarda`), não entrada externa. Sem superfície de injeção.
- **Idempotência real**: upserts por chave natural + delete-then-insert de
  alternativas/gabarito; rodar N vezes converge no mesmo estado.
- **Separação extração × seleção de corpus**: a extração é fiel (todas as
  questões) e a política de inclusão é uma flag reversível (`incluida_corpus`,
  `motivo_exclusao`), o que é metodologicamente correto para um benchmark.
- **Carga transacional**: tudo num `with conn` → commit no fim; parsing feito em
  memória *antes* de abrir a transação ("falha alto, BD intacto").

## Issues por severidade

| # | Arquivo | Local | Issue | Severidade |
|---|---------|-------|-------|------------|
| 1 | (projeto) | — | Cobertura de testes = 0. Para um pipeline de extração heurística cujo output é o corpus de um benchmark, a ausência de testes é o maior risco de correção. | 🟠 Alto |
| 2 | parse_provas.py | `parse_gabarito` (489-530) | Parser de gabarito por tokenização posicional (`\d{1,3}` seguido de `[A-E]`) é frágil: um número seguido coincidentemente por uma letra A–E no texto vira falso gabarito. Sem validação de cobertura (todas as questões da faixa têm resposta?). | 🟠 Alto |
| 3 | carregar_bd.py | `recriar_schema` (236-243) | `DROP SCHEMA public CASCADE` via `psql` sem confirmação. Protegido por flag explícita, mas um erro de digitação no `--dsn` apontando para outro banco apaga tudo, sem dry-run nem checagem do nome do BD. | 🟡 Médio |
| 4 | carregar_bd.py / parse_provas.py | imports | Dependem de `scripts/` estar no `sys.path` (só verdade ao rodar `python scripts/x.py`). Não é um pacote; `import` quebra se chamado de outro cwd ou empacotado. | 🟡 Médio |
| 5 | parse_provas.py vs download_provas.py | `carregar_manifesto`, `escrever_json_atomico` | Funções utilitárias duplicadas entre módulos, com pequenas divergências (uma faz `sort_keys`, a outra não). Risco de drift. | 🟡 Médio |
| 6 | parse_provas.py | `marcar_figuras` (429-483) | Usa `id(q)` como chave de dicts auxiliares porque `Questao` é dataclass não-hashável. Funciona, mas é um smell frágil (reuso de id após GC). | 🟢 Baixo |
| 7 | download_provas.py | `main` (398-407) | Re-hashing (`_hash_arquivo`) de todo PDF existente a cada execução. Correto para integridade, mas é O(tamanho) de IO por arquivo a cada run; escala mal num corpus grande. | 🟢 Baixo |
| 8 | schema.sql | `questao` | Sem índice em `incluida_corpus` para a consulta "corpus do benchmark". Irrelevante no volume atual; relevante se o corpus crescer. | 🟢 Baixo |
| 9 | parse_provas.py | tipos | Anotações genéricas (`list`, `dict`, `tuple`) sem parâmetros em vários pontos; reduz o valor do type-checking. | 🟢 Baixo |

## Detalhamento

### 1. Ausência de testes (Alto)

O coração da POC é extração heurística de PDF — geometria de colunas, limiares de
figura raster/vetor, regex de marcadores. São exatamente o tipo de regra que
quebra silenciosamente quando o layout muda. Hoje a única rede de proteção é a
inspeção manual (`revisao_grupo_a.md`). Recomendado:

- Testes de unidade puros (sem PDF) para a lógica determinística: `_coluna`,
  `_area_do_numero`, `detectar_faixas_area`, `aplicar_politica`, `parse_gabarito`
  (alimentando texto sintético), `_fracao_achatada`.
- Um teste de *golden file* por edição: fixar o nº esperado de questões por área
  e o nº de incluídas no corpus para 2015 e 2025, falhando se a extração regredir.
- Teste de idempotência do loader contra um Postgres efêmero (ex.: testcontainers
  ou um schema temporário): carregar duas vezes e checar contagens estáveis.

### 2. Robustez do parser de gabarito (Alto)

`parse_gabarito` varre tokens procurando `número` → `letra(s)`. Dois riscos:

- **Falso positivo**: qualquer "123" seguido de "A" no fluxo de texto é lido como
  gabarito. Mitigar ancorando ao layout esperado (colunas QUESTÃO/GABARITO) ou
  validando que os números extraídos formam as faixas esperadas da prova.
- **Sem verificação de completude**: se o gabarito perder questões, elas saem do
  corpus por "sem resposta no gabarito" sem alarme alto. Sugiro comparar o
  conjunto de números do gabarito com as faixas detectadas na prova e logar um
  aviso explícito de divergência (hoje isso só aparece, indiretamente, na contagem
  `sem_gabarito`).

### 3. `recriar_schema` destrutivo (Médio)

```python
subprocess.run(["psql", "-d", dsn, "-c", "DROP SCHEMA public CASCADE; ..."], check=True)
```

Mitigações de baixo custo: (a) exigir confirmação interativa ou um segundo flag
`--sim-apague-tudo`; (b) ecoar o nome do banco-alvo antes; (c) abortar se o nome
do BD não casar um padrão esperado (ex.: contém `enem`). Também cria uma
dependência extra no binário `psql` enquanto o resto usa `psycopg` — poderia
rodar o DDL pela própria conexão psycopg e remover o `psql`.

### 4. Imports dependentes de cwd (Médio)

`from cores import CORES` e `from parse_provas import ...` só resolvem porque o
diretório do script entra no `sys.path` ao executar `python scripts/x.py`.
Transformar `scripts/` num pacote (com `__init__.py` e imports relativos, ou um
`pyproject.toml` com entry points) torna a execução robusta a cwd e empacotamento.

### 5. Utilitários duplicados (Médio)

`carregar_manifesto` e `escrever_json_atomico` existem nos dois módulos. Já há um
precedente bom de centralização (`cores.py`). Extrair um `io_utils.py` (ou
similar) elimina o risco de as duas cópias divergirem — já divergem hoje
(`sort_keys=True` só numa delas).

### 6–9. Baixo

- `id(q)` em `marcar_figuras`: dar a `Questao` uma chave estável (ex.: `(numero,
  lingua)` por grupo, ou `eq=False` para reabilitar hash por identidade de forma
  explícita) deixa a intenção clara.
- Re-hashing: aceitável; se incomodar, cachear mtime+tamanho e só re-hashear em
  mudança.
- Índice `incluida_corpus` e type hints: cosméticos no volume atual.

## Notas que NÃO são problema (decisões corretas)

- "Registra e segue" no processamento de lote (`noqa: BLE001`) é a escolha certa
  para um pipeline de ETL — um PDF ruim não deve derrubar os demais.
- Derivar área/língua/faixa do *cabeçalho do PDF* em vez do manifesto está certo:
  o manifesto fixa dia→área pelo layout pós-2017, incorreto para 2015.
- `numero_execucao BETWEEN 1 AND 5` no schema reflete o desenho experimental
  (5 execuções/questão), não um número mágico solto.
