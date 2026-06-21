# Checklist de revisão manual — Grupo A (extração de alternativas)

Questões em que a extração automática das alternativas falhou ou foi excluída por
não ter 5 alternativas textuais. Conferir contra o PDF do caderno **AZUL** e marcar.

Divide-se em dois tipos:

- **A1 — Falhas reais de extração (recuperar):** as alternativas *são* texto, mas
  frações/intervalos vêm "empilhados" no PDF (numerador, letra e denominador em
  linhas separadas) e o parser não casou o padrão `LETRA\t...`. **Conteúdo
  recuperável** — basta confirmar a reconstrução abaixo. São **3 questões**.
- **A2 — Dependem de elemento visual:** ou as alternativas A–E são diagramas/
  figuras, ou o enunciado depende de uma figura. **Já marcadas `tem_imagem=true`
  pelo parser** (motivo "depende de elemento visual") — exclusão correta, sem
  texto a recuperar. Listadas só para conferência. São **6 questões**.

---

## A1 — Falhas reais de extração (recuperar) — 3 questões

> ✅ **Resolvidas** — corrigidas em `data/revisoes/revisoes.json` e carregadas no BD
> (`incluida_corpus=true`, `revisado_em` carimbado). Re-rodar `carregar_bd.py` reaplica.

### [x] 2015 · CN · Q70 · pág. 25 · gabarito **B**
Enunciado: *"A razão entre os alcances Dd/Dm ... é igual a"*
Extração atual (corrompida): `A:"4 1 ." B:"2 1." C:"2." D:"4." E:""`
Reconstrução sugerida (frações):
- A) 1/4   B) 1/2   C) 1   D) 2   E) 4

### [x] 2015 · MT · Q142 · pág. 20 · gabarito **C**
Enunciado: *"...Qual é a probabilidade de a senha sorteada ser um número de 1 a 20?"*
Extração atual: alternativas vazias (todas foram para dentro do enunciado).
Reconstrução sugerida (frações):
- A) 1/100   B) 19/100   C) 20/100   D) 21/100   E) 80/100

### [x] 2015 · MT · Q150 · pág. 23 · gabarito **A**
Enunciado: *"O preço p, em reais, do pão especial nessa promoção deverá estar no intervalo"*
Extração atual: alternativas vazias (a letra vem **depois** do texto no PDF).
Reconstrução sugerida (intervalos, totalmente textuais):
- A) R$ 0,50 ≤ p < R$ 1,50
- B) R$ 1,50 ≤ p < R$ 2,50
- C) R$ 2,50 ≤ p < R$ 3,50
- D) R$ 3,50 ≤ p < R$ 4,50
- E) R$ 4,50 ≤ p < R$ 5,50

---

## A2 — Dependem de elemento visual (exclusão correta) — 6 questões

> Já marcadas `tem_imagem=true` pelo parser (motivo "depende de elemento visual").
> Não há texto a recuperar; listadas só para conferência.

### [ ] 2015 · CN · Q53 · pág. 19 · gabarito **A**
*"Expressa em termos do comprimento de onda (λ)..."* — **depende da figura**: o enunciado cita "raios 2 e 5", "caminho em 3 e 4", que são rótulos no esquema. As alternativas (frações λ/4, λ/2, 3λ/4, λ, 2λ) até são texto, mas sem a figura a questão não se responde.

### [ ] 2015 · CN · Q68 · pág. 24 · gabarito **E**
*"Qual dos circuitos esboçados atende às exigências?"* — alternativas A–E são **5 esquemas de circuito elétrico**.

### [ ] 2015 · MT · Q154 · pág. 24 · gabarito **E**
Depende da **figura** (curva y = log(x) do vidro) e as alternativas são expressões com radicais empilhados. Questão depende de elemento visual.

### [ ] 2015 · MT · Q167 · pág. 28 · gabarito **E**
*"A figura que representa a forma da bandeirinha pronta é"* — alternativas A–E são **5 figuras**.

### [ ] 2025 · CN · Q119 · pág. 9 · gabarito **B**
*"O diagrama que representa o circuito construído pelo eletrotécnico é:"* — alternativas A–E são **5 diagramas de circuito**.

### [ ] 2025 · CN · Q130 · pág. 13 · gabarito **E**
*"A configuração adequada do circuito e o valor do resistor de proteção ... são:"* — alternativas A–E são **5 diagramas de circuito**.

---

### Resumo

| Tipo | Questões | Ação |
|---|---|---|
| A1 — recuperar texto | 2015 CN Q70, MT Q142, MT Q150 | digitar alternativas confirmadas |
| A2 — visual (auto-excluída) | 2015 CN Q53, CN Q68, MT Q154, MT Q167; 2025 CN Q119, Q130 | nenhuma (já `tem_imagem=true`); só conferir |
