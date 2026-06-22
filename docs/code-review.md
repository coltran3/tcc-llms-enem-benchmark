# Code Review — POC do Benchmark de LLMs no ENEM

Revisão do repositório completo: pipeline de corpus (`download_provas.py`,
`parse_provas.py`, `carregar_bd.py`, `cores.py`, `db/schema.sql`) e a nova etapa
de execução (`executar_llms.py`, `scripts/provedores/`, `prompts/`). Lente:
segurança, correção, performance e manutenibilidade. Estado revisado: commit
`fdcd119`.

## Resumo

A POC continua coesa e bem pensada, e a etapa 4 (execução nas LLMs) preserva os
princípios das anteriores: idempotência, separação de responsabilidades e
honestidade sobre o que ainda é provisório (os `⚠` nos seeds). A camada de
provedores (ADR-006) é uma boa peça de design — contrato neutro à API, ponto de
extensão único. Os pontos de atenção são poucos e a maioria já vinha da rodada
anterior; o achado novo mais relevante é **metodológico**: 5 execuções por
questão a `temperatura=0.0` são quase determinísticas, então não medem a variância
que o desenho de "5 execuções" sugere.

**Veredito:** Aprovar com ressalvas — resolver a questão temperatura×5-execuções
(decisão metodológica) e os testes antes de rodadas reais e de escalar o corpus.

## Como a etapa 4 toca as partes antigas

A nova etapa foi acoplada de forma enxuta; os módulos antigos de Python **não
mudaram**. Os pontos de contato são:

| Onde | Mudança | Observação |
|---|---|---|
| `requirements.txt` | +`openai>=1.0` | Import preguiçoso em `openai_compat.py` mantém o pacote `provedores` importável sem a dep — `--dry-run` roda sem ela. Bom. |
| `db/schema.sql` | +seed de 6 `modelo` | Acopla o BD ao `registro.py` pelo **texto** de `modelo.provedor` (ex.: "Moonshot AI"). Se os dois divergirem, `obter_provedor` falha em runtime — ver issue #11. |
| `data/revisoes/revisoes.json` | +~25 revisões (triagem) | Exercita muito mais a precedência de `carregar_bd.py`: agora há exclusões manuais (`incluida_corpus=false`) e confirmações sem conteúdo. Ver issue #10. |
| Corpus (`incluida_corpus`) | `executar_llms.py` lê o corpus por esse flag + presença de gabarito | Consistente com ADR-003. As exclusões manuais da triagem saem corretamente do benchmark. |

Nenhum acoplamento escondido: a etapa 4 lê o BD e o template do prompt, e escreve
`execucao`/`resposta`. A fronteira corpus↔execução é limpa.

## Issues por severidade

| # | Arquivo | Local | Issue | Severidade |
|---|---------|-------|-------|------------|
| 1 | (projeto) | — | Cobertura de testes = 0. Agora há ainda mais lógica pura e testável sem rede (`extrair_letra`, `carregar_template`, `montar_mensagens`, `motivo_indisponivel`). | 🟠 Alto |
| 2 | executar_llms.py / schema / prompt | defaults | **5 execuções a `temperatura=0.0`**: o desenho ("5 execuções independentes", schema/prompt) pressupõe variância, mas temp 0 é ~determinístico → 5 respostas quase idênticas. Decidir: subir a temperatura nas múltiplas execuções OU justificar 1 execução a temp 0. | 🟠 Alto |
| 3 | parse_provas.py | `parse_gabarito` | Parser de gabarito por tokenização posicional, frágil e sem validação de cobertura (herdado da rodada anterior). | 🟠 Alto |
| 4 | openai_compat.py | `responder` (62-65) | `logprob_escolhida` é sempre `None`, embora `expoe_logprobs`/`pedir_logprobs` ativem `logprobs=True` na API. A coluna `resposta.logprob_escolhida` nunca é preenchida hoje — recurso "plumbed" mas não implementado. | 🟡 Médio |
| 5 | carregar_bd.py / executar_llms.py / schema | `recriar_schema` | `DROP SCHEMA public CASCADE` via `psql` sem confirmação (herdado). | 🟡 Médio |
| 6 | scripts/ | imports | Pacote `provedores` é importável (tem `__init__.py`), mas `executar_llms.py` ainda faz `from provedores import ...` dependendo de `scripts/` no `sys.path`. Sem `pyproject.toml`, quebra fora do cwd esperado. | 🟡 Médio |
| 7 | executar_llms.py | `carregar_corpus` (188-209) | Reimplementa os joins de `vw_questao` em vez de reusar a view. Duplicação de regra (definição de corpus). | 🟢 Baixo |
| 8 | executar_llms.py | `LETRAS` (52) | `LETRAS` redefinido localmente; `parse_provas`/`carregar_bd` já o exportam. | 🟢 Baixo |
| 9 | parse_provas.py / download_provas.py | utilitários | `carregar_manifesto`/`escrever_json_atomico` duplicados entre módulos (herdado). | 🟢 Baixo |
| 10 | carregar_bd.py | `carregar_questao` (179-198) | Revisão sem conteúdo (só `observacao`) assume `incluida_corpus=True` por padrão → **força** a questão ao corpus, sobrepondo qualquer motivo de exclusão do parser, não só o flag confirmado. Footgun. | 🟡 Médio |
| 11 | schema.sql / registro.py | acoplamento por string | `modelo.provedor` (seed) tem de bater exatamente com a chave em `PROVEDORES`. Drift silencioso → falha só em runtime. | 🟢 Baixo |

## Detalhamento dos achados novos

### 2. Temperatura 0 vs. 5 execuções (Alto, metodológico)

`--execucoes` default 5 e `--temperatura` default 0.0; o adaptador envia
`temperature=0` quando o valor não é `None`. A `prompts/zero_shot_cot.txt` diz "5
execuções independentes… temperatura padrão da API", mas o código fixa 0.0. Com
temperatura 0 a saída é ~determinística, então as 5 execuções tendem a coincidir e
não capturam a variabilidade que normalmente justifica repetir. Opções:

- Se o objetivo é **consistência/variância**: usar temperatura > 0 (ex.: o padrão
  da API, passando `--temperatura` que vire `None` → não enviar) nas 5 execuções.
- Se o objetivo é **resposta determinística**: 1 execução a temp 0 basta; reduzir
  o default e ajustar o texto do schema/prompt.

Em qualquer caso, alinhar código, comentário do schema (`5 por questão/modelo`) e
prompt. Hoje os três se contradizem.

### 4. `logprob_escolhida` sempre nulo (Médio)

`expoe_logprobs` (BD) → `pedir_logprobs` → `kwargs["logprobs"]=True`, mas o retorno
fixa `logprob_escolhida=None` (alinhar token↔letra ficou para depois). Resultado:
a coluna nunca é preenchida, embora dois modelos estejam marcados `expoe_logprobs`.
Não é bug — é feature adiada —, mas convém documentar que a coluna está inativa
(ou ao menos extrair o logprob do primeiro token quando trivial), para a análise
não assumir que o dado existe.

### 10. Revisão "confirmada OK" força inclusão (Médio)

Várias revisões novas têm só `observacao` ("confirmada OK — falso-positivo"). Em
`carregar_questao`, `incluida = rev.get("incluida_corpus", True)` → o default
**inclui** a questão. Isso resolve o caso pretendido (desfazer um
`revisar_manual` falso-positivo), mas o mecanismo não distingue "confirmo este
flag" de "force ao corpus": uma revisão vazia sobre uma questão excluída por
*outro* motivo (ex.: <5 alternativas reais) a colocaria no corpus com extração
incompleta. Hoje todas as confirmações são de itens com alternativas íntegras, mas
o footgun existe. Sugestão: numa revisão sem conteúdo, herdar `incluida_corpus` do
parser em vez de assumir `True`, ou exigir o campo explícito ao reincluir.

### 11. Acoplamento por string BD↔registro (Baixo)

`modelo.provedor` no seed ("OpenAI", "Google", "Moonshot AI", …) é a chave de
`PROVEDORES`. Um typo num dos lados só aparece quando o modelo roda. `--listar-modelos`
ajuda (mostra "adaptador não implementado"), mas um teste que cheque que todo
`modelo.provedor` semeado existe no registro (ou está conscientemente adiado, como
Anthropic) fecharia a lacuna.

## Pontos fortes (incluindo a etapa 4)

- **Caminho de submissão único e justo**: extração da letra e reprompt vivem no
  orquestrador, iguais para todo modelo (ADR-006). O adaptador faz só I/O.
- **`--dry-run` não escreve no banco**: exercita corpus→prompt→parse com provedor
  falso, sem chave, custo nem contaminar o benchmark via idempotência. Excelente
  para CI e para validar o fluxo.
- **Idempotente e resumível**: cada execução é uma linha única `(questao, modelo,
  fase, nº)`; `garantir_execucao` reseta pendente/erro e o commit é por execução —
  re-rodar retoma de onde parou. A escolha de autocommit + `with conn.transaction()`
  nos trechos atômicos é adequada para trabalho externo longo.
- **Segredos só por env**: o registro guarda o *nome* da env var, nunca o valor;
  nada de chave em log ou no BD.
- **`extrair_letra` robusto**: âncora `RESPOSTA:` + fallbacks (`ALTERNATIVA`,
  letra isolada na última linha), pegando a última ocorrência como resposta final.
- **Honestidade dos seeds**: os `⚠` em `identificador_api`/`base_url` deixam claro
  o que precisa de verificação antes de rodadas reais.
- **Sem N+1**: `carregar_corpus` busca todas as alternativas num `ANY(%s)`; o
  corpus é carregado uma vez e reusado entre modelos.
- **SQL parametrizado** em toda a etapa 4.

## Notas que NÃO são problema

- Import preguiçoso do SDK `openai` em `openai_compat.py` é a escolha certa: mantém
  `provedores` importável sem a dependência (dry-run e testes não precisam dela).
- `noqa: BLE001` ao normalizar falhas do SDK em `ErroProvedor` é apropriado — o
  orquestrador trata e segue, não derruba o lote.
- `replace` literal em `montar_mensagens` (em vez de `str.format`) está correto:
  enunciados de ENEM têm chaves `{ }` (conjuntos, LaTeX) que quebrariam o format.

## Resolução

Todos os achados foram endereçados após a revisão (corpus de testes, decisões
metodológicas e correções pontuais). Resumo por issue:

| # | Sev. | Resolução |
|---|------|-----------|
| 1 | 🟠 | Suíte `tests/` (29 testes, `unittest`, sem rede/banco): `extrair_letra`, `carregar_template`, `montar_mensagens`, `motivo_indisponivel`, `_resolver_inclusao`, `validar_cobertura_gabarito` e o contrato seed↔registro. Golden tests por edição seguem como evolução. |
| 2 | 🟠 | Decisão: **5 execuções na temperatura padrão da API**. `--temperatura` default = `None` (não envia → padrão da API); `RequisicaoLLM.temperatura` default `None`; comentário do schema (`execucao.temperatura`) e o prompt alinhados. |
| 3 | 🟠 | `validar_cobertura_gabarito` (em `parse_provas`) avisa número no gabarito sem questão parseada e questão sem resposta não anulada; chamada em `processar_grupo`. |
| 4 | 🟡 | Coluna `logprob_escolhida` documentada como **inativa** em `db/schema.sql`, `provedores/base.py` e `openai_compat.py` (alinhamento token↔letra segue adiado). |
| 5 | 🟡 | `confirmar_recriacao` exige confirmação antes do `DROP SCHEMA public CASCADE`; flag `--sim`/`--yes` para uso não interativo; sem TTY e sem `--sim`, aborta. |
| 6 | 🟡 | Guard de `sys.path` (diretório dos scripts) em `download_provas`, `parse_provas`, `carregar_bd` e `executar_llms` — imports-irmãos robustos a cwd/`-m`. `pyproject.toml` segue como evolução. |
| 7 | 🟢 | `carregar_corpus` reusa `vw_questao` (corpus/área/edição já resolvidos na view) em vez de refazer os joins. |
| 8 | 🟢 | `LETRAS` (não usado) removido de `executar_llms`. |
| 9 | 🟢 | `scripts/jsonio.py` centraliza `ler_json`/`escrever_json_atomico`; `download_provas` e `parse_provas` passam a usá-lo. |
| 10 | 🟡 | `_resolver_inclusao` herda `incluida_corpus`/`motivo_exclusao` do parser quando a revisão não os declara — revisão "confirmada OK" não força ao corpus item excluído por outro motivo. |
| 11 | 🟢 | `tests/test_provedores.py` checa, nos dois sentidos, que todo `modelo.provedor` semeado tem adaptador (ou é diferido) e vice-versa. |
