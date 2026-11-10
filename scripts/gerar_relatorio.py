"""Gera o .tex do relatório de estudo (acurácia e consistência) a partir do JSON de
estatisticas.py --inferencia."""
import json
import sys
from math import floor, log10, log2

entrada, saida = sys.argv[1], sys.argv[2]
d = json.load(open(entrada))

N = d["cochran_q"][0]["n_questoes"]
modelos = [r["modelo"] for r in d["bootstrap_acuracia"]]


def num(v, casas=3):
    return f"{v:.{casas}f}".replace(".", "{,}")


def pct(v, casas=1):
    return f"{100 * v:.{casas}f}".replace(".", "{,}")


def pval(v):
    if v >= 0.9995:
        return "1{,}000"
    if v >= 0.001:
        return num(v, 3)
    e = floor(log10(v))
    m = v / 10 ** e
    return f"${m:.2f}".replace(".", "{,}") + f" \\times 10^{{{e}}}$"


def ic(r, f=pct):
    return f"{f(r['ic95_inf'])} a {f(r['ic95_sup'])}"


mc = {(r["modelo_a"], r["modelo_b"]): r for r in d["mcnemar_holm"]}
bd = {(r["modelo_a"], r["modelo_b"]): r for r in d["bootstrap_diferenca_pares"]}
assert list(mc) == list(bd)

maioria = {}
for (a, b), r in mc.items():
    maioria[a] = r["acuracia_maioria_a"]
    maioria[b] = r["acuracia_maioria_b"]

# Posição de cada par na ordenação crescente dos p-valores (para o passo do Holm).
ordenados = sorted(mc, key=lambda k: mc[k]["p_valor"])
posicao = {k: i + 1 for i, k in enumerate(ordenados)}
M = len(mc)

geral = {r["modelo"]: r for r in d["bootstrap_acuracia"]}
asr = {r["modelo"]: r for r in d["answer_stability_rate"]}
exec_ = {r["modelo"]: r for r in d["acuracia_geral"]}
por_area = {(r["area"], r["modelo"]): r for r in d["bootstrap_acuracia_por_area"]}
por_ano = {(r["ano"], r["modelo"]): r for r in d["bootstrap_acuracia_por_ano"]}
areas = ["LC", "CH", "CN", "MT"]
anos = sorted({k[0] for k in por_ano})
n_area = {a: por_area[(a, modelos[0])]["n_questoes"] for a in areas}
n_ano = {a: por_ano[(a, modelos[0])]["n_questoes"] for a in anos}
q = d["cochran_q"][0]

nao_sig = [k for k in mc if not mc[k]["significativo"]]
contem_zero = [k for k in bd if bd[k]["ic95_inf"] <= 0 <= bd[k]["ic95_sup"]]
divergem = [k for k in mc if (k in contem_zero) != (k in nao_sig)]

cons = {(r["modelo"], r["metrica"]): r for r in d["bootstrap_consistencia"]}
cons_area = {(r["area"], r["modelo"], r["metrica"]): r for r in d["bootstrap_consistencia_por_area"]}
cons_ano = {(r["ano"], r["modelo"], r["metrica"]): r for r in d["bootstrap_consistencia_por_ano"]}
padroes = {r["modelo"]: r for r in d["padroes_resposta"]}
PADROES = [c for c in d["padroes_resposta"][0] if c != "modelo"]
instaveis = {r["modelo"]: r["n_instaveis"] for r in d["entropia_respostas"]}
por_estab = sorted(modelos, key=lambda m: -cons[(m, "asr")]["valor"])
EXEMPLOS = [("5", "AAAAA"), ("4-1", "AAAAB"), ("3-2", "AAABB"), ("3-1-1", "AAABC"),
            ("2-2-1", "AABBC"), ("2-1-1-1", "AABCD"), ("1-1-1-1-1", "ABCDE")]


def h_bits(padrao):
    return sum(-k / 5 * log2(k / 5) for k in map(int, padrao.split("-")))


def pares_txt(pares):
    return "; ".join(a + r" $\times$ " + b for a, b in pares)


L = []
w = L.append

w(r"""\documentclass[11pt,a4paper]{article}
\usepackage[T1]{fontenc}
\usepackage[utf8]{inputenc}
\usepackage[brazilian]{babel}
\usepackage{lmodern}
\usepackage[margin=2.3cm]{geometry}
\usepackage{booktabs,array,amsmath,xcolor,colortbl,parskip,enumitem}
\usepackage[most]{tcolorbox}
\usepackage[hidelinks]{hyperref}
\definecolor{destaque}{HTML}{FFF3C4}
\definecolor{azul}{HTML}{1F4E79}
\newtcolorbox{caixa}[1]{colback=azul!4,colframe=azul!60,boxrule=0.5pt,arc=2pt,
  left=6pt,right=6pt,top=5pt,bottom=5pt,title={#1},fonttitle=\bfseries\small,breakable}
\setlist{itemsep=2pt,topsep=3pt}
\renewcommand{\arraystretch}{1.15}
\title{\textbf{Análise estatística de acurácia e consistência}\\[4pt]
\large Resultados completos e guia de leitura}
\author{TCC: LLMs no ENEM (benchmark)}
\date{Gerado em 10 de novembro de 2026}
\begin{document}
\maketitle
\tableofcontents
\newpage
""")

# ---------------------------------------------------------------- 1
w(r"\section{O que este documento é}")
w(rf"""
Este documento reúne \textbf{{todos}} os números produzidos pelo bloco de inferência
estatística do \textit{{benchmark}} (comando \texttt{{estatisticas.py -{{}}-inferencia}}) e
explica, sem pressupor conhecimento prévio de estatística, o que cada número é, como
foi calculado e o que ele permite ou não permite afirmar. A ideia é que ele sirva
primeiro para estudo e depois como base para a redação dos resultados e da conclusão.

Os parâmetros da análise foram fixados na ADR-010 (\texttt{{docs/architecture.md}})
\textbf{{antes}} de olhar os resultados, para que nenhuma escolha fosse feita em função
do que os dados mostrassem. As Seções \ref{{sec:asr}} a \ref{{sec:recortes}} tratam da
consistência das respostas (ASR, ADR e entropia), com os parâmetros da ADR-011.

\subsection{{Os dados}}

\begin{{itemize}}
\item \textbf{{{len(modelos)} modelos}}: {", ".join(modelos)}.
\item \textbf{{{N} questões}} do ENEM, edições de {anos[0]} a {anos[-1]}, todas respondidas por todos os modelos.
\item \textbf{{5 execuções}} de cada questão por modelo, na temperatura padrão da API.
  São {N} $\times$ 5 = {N * 5} respostas por modelo e {N * 5 * len(modelos)} no total.
\item A coleta está completa: nenhum par (questão, modelo) tem menos de 5 execuções.
\item Resposta sem alternativa válida conta como \textbf{{erro}}. Isso só ocorreu em
  10 execuções, todas do Kimi K2.6. Na consistência ela é tratada de outra forma
  (Seção \ref{{sec:asr}}).
\end{{itemize}}

\begin{{center}}
\begin{{tabular}}{{lrrrrr}}
\toprule
 & LC & CH & CN & MT & Total \\
\midrule
Questões no corpus & {n_area['LC']} & {n_area['CH']} & {n_area['CN']} & {n_area['MT']} & {N} \\
\bottomrule
\end{{tabular}}

\smallskip
{{\small LC: Linguagens e Códigos; CH: Ciências Humanas; CN: Ciências da Natureza; MT: Matemática.}}

\medskip
\begin{{tabular}}{{l{'r' * len(anos)}}}
\toprule
Edição & {" & ".join(str(a) for a in anos)} \\
\midrule
Questões & {" & ".join(str(n_ano[a]) for a in anos)} \\
\bottomrule
\end{{tabular}}
\end{{center}}

\subsection{{Os parâmetros fixados (ADR-010)}}

\begin{{itemize}}
\item \textbf{{Nível de significância}} $\alpha = 0{{,}}05$.
\item \textbf{{Unidade de análise}}: a questão, não a execução. As 5 execuções de uma
  questão são medidas repetidas da mesma coisa, não 5 observações independentes.
\item \textbf{{\textit{{Bootstrap}}}} estratificado por área, 10.000 réplicas, intervalo de
  95\% por percentil, semente 0.
\item \textbf{{Voto da maioria}}: o modelo ``acertou'' a questão se acertou em pelo
  menos 3 das 5 execuções.
\item \textbf{{Q de Cochran}} como teste global dos {len(modelos)} modelos.
\item \textbf{{McNemar exato}} para cada um dos {M} pares de modelos, com
  \textbf{{correção de Holm}}.
\end{{itemize}}
""")

# ---------------------------------------------------------------- 2
w(r"\section{Conceitos mínimos para ler os resultados}")
w(r"""
\subsection{Hipótese nula, p-valor e nível de significância}

Todo teste estatístico parte de uma \textbf{hipótese nula}, que é a afirmação
``sem graça'': não há diferença, os modelos são igualmente bons. O teste pergunta:
\textit{se a hipótese nula fosse verdadeira, quão provável seria observar dados tão
extremos quanto os que observei?} Essa probabilidade é o \textbf{p-valor}.

\begin{itemize}
\item p-valor \textbf{pequeno}: os dados seriam muito improváveis se não houvesse
  diferença; logo, \textbf{rejeita-se} a hipótese nula e diz-se que a diferença é
  \textbf{estatisticamente significativa}.
\item p-valor \textbf{grande}: os dados são compatíveis com a ausência de diferença;
  \textbf{não se rejeita} a hipótese nula.
\end{itemize}

O limite entre ``pequeno'' e ``grande'' é o \textbf{nível de significância} $\alpha$,
aqui 0,05. Ele é a chance que se aceita correr de declarar uma diferença que não
existe (erro do tipo I).

\begin{caixa}{Dois cuidados de linguagem}
\begin{itemize}
\item Nunca se ``aceita'' ou ``prova'' a hipótese nula. Um p-valor grande significa
  apenas que os dados \textbf{não trouxeram evidência suficiente} de diferença. O
  correto é ``não foi possível distinguir os dois modelos'', e não ``os dois modelos
  são iguais''.
\item \textbf{Significativo não quer dizer grande.} Com muitas questões, diferenças
  pequenas já são detectadas. O teste diz se a diferença é real; o \textbf{tamanho}
  da diferença quem mostra é a própria diferença e o seu intervalo de confiança.
\end{itemize}
\end{caixa}

\subsection{Intervalo de confiança}

As questões do corpus são uma amostra das questões que o ENEM poderia ter. Com
outras questões do mesmo tipo, a acurácia de um modelo sairia um pouco diferente. O
\textbf{intervalo de confiança de 95\%} é a faixa de valores em que a acurácia
``verdadeira'' do modelo plausivelmente está, dada essa incerteza. Quanto mais
questões, mais estreito o intervalo.

\subsection{Dados pareados}

Todos os modelos responderam \textbf{às mesmas} questões. Isso permite comparar dois
modelos questão a questão, o que é muito mais informativo do que comparar só os
totais: uma questão difícil é difícil para os dois, e essa dificuldade comum se
cancela na comparação. Todos os testes e a diferença por \textit{bootstrap} deste
documento exploram esse pareamento.
""")

# ---------------------------------------------------------------- 3
w(r"\section{As duas acurácias}")
w(r"""
Como cada questão foi respondida 5 vezes, há duas maneiras de resumir o desempenho
de um modelo, e a análise usa as duas, cada uma no seu lugar.

\begin{itemize}
\item \textbf{Acurácia média das execuções.} De todas as respostas do modelo, que
  fração está certa. Uma questão acertada em 4 das 5 execuções contribui com 0,8.
  É a acurácia da Equação de acurácia da monografia e a usada no \textit{bootstrap}.
\item \textbf{Acurácia pelo voto da maioria.} Cada questão vira um único ``acertou''
  ou ``errou'': acertou se acertou em pelo menos 3 das 5 execuções. É a usada no Q
  de Cochran e no McNemar, porque esses testes exigem um sim ou não por questão.
\end{itemize}
""")
w(r"\begin{center}\small\begin{tabular}{lrrrr}\toprule")
w(r"Modelo & Execuções & Acurácia média & Questões certas & Acurácia pela \\")
w(rf" & certas (de {N * 5}) & das execuções (\%) & pela maioria (de {N}) & maioria (\%) \\\midrule")
for m in modelos:
    certas = round(exec_[m]["acuracia"] * exec_[m]["n_execucoes"])
    w(rf"{m} & {certas} & {pct(geral[m]['acuracia_media_execucoes'], 2)} & "
      rf"{round(maioria[m] * N)} & {pct(maioria[m], 2)} \\")
w(r"\bottomrule\end{tabular}\end{center}")
w(r"""
As duas ficam próximas, mas a da maioria é sempre igual ou um pouco maior nestes
dados: uma questão acertada em 3 ou 4 das 5 execuções vale 0,6 ou 0,8 na média e 1
na maioria. \textbf{Ao escrever, sempre diga qual das duas está sendo citada.}
""")

# ---------------------------------------------------------------- 4
w(r"\section{Acurácia geral com intervalo de confiança (\textit{bootstrap})}")
w(rf"""
\subsection{{Como o \textit{{bootstrap}} funciona}}

Não é possível aplicar outros ENEMs aos modelos para ver quanto a acurácia varia.
O \textit{{bootstrap}} simula isso usando o próprio corpus:

\begin{{enumerate}}
\item Sorteiam-se {N} questões do corpus \textbf{{com reposição}}: a mesma questão
  pode sair mais de uma vez e outras ficam de fora. Cada questão sorteada leva junto
  as suas 5 execuções.
\item Calcula-se a acurácia de cada modelo nesse corpus sorteado.
\item Repete-se isso 10.000 vezes. Obtêm-se 10.000 acurácias por modelo.
\item O intervalo de 95\% vai do percentil 2,5 ao percentil 97,5 dessas 10.000
  acurácias: é a faixa central que contém 95\% delas.
\end{{enumerate}}

\textbf{{Estratificado por área}} significa que o sorteio é feito separadamente dentro
de cada área: toda réplica tem exatamente {n_area['LC']} questões de LC,
{n_area['CH']} de CH, {n_area['CN']} de CN e {n_area['MT']} de MT, como o corpus.
Sem isso, uma réplica poderia sair com mais Matemática por acaso e a acurácia
cairia por causa da composição, não do modelo.

\textbf{{Semente 0}} fixa o gerador de números aleatórios: rodar de novo dá
exatamente os mesmos intervalos.

\subsection{{Resultado}}
""")
w(r"\begin{center}\begin{tabular}{lrrr}\toprule")
w(r"Modelo & Acurácia média das & IC 95\% (\%) & Largura do \\")
w(r" & execuções (\%) & & intervalo (p.p.) \\\midrule")
for m in modelos:
    r = geral[m]
    w(rf"{m} & {pct(r['acuracia_media_execucoes'], 2)} & {pct(r['ic95_inf'], 2)} a {pct(r['ic95_sup'], 2)} & "
      rf"{pct(r['ic95_sup'] - r['ic95_inf'], 2)} \\")
w(r"\bottomrule\end{tabular}\end{center}")
g0, g6 = geral[modelos[0]], geral[modelos[-1]]
w(rf"""
\textbf{{Como ler.}} Para o {modelos[0]}: a acurácia observada foi
{pct(g0['acuracia_media_execucoes'], 2)}\%, e em questões desse tipo ela está, com 95\% de
confiança, entre {pct(g0['ic95_inf'], 2)}\% e {pct(g0['ic95_sup'], 2)}\%. ``p.p.'' é ponto
percentual.

Repare que o intervalo do {modelos[-1]} é o mais largo
({pct(g6['ic95_sup'] - g6['ic95_inf'], 2)} p.p.). Isso é esperado: uma proporção perto de
100\% varia menos de amostra para amostra do que uma mais distante.

\begin{{caixa}}{{Por que não comparar modelos olhando se os intervalos se sobrepõem}}
É tentador concluir que dois modelos diferem quando os intervalos não se cruzam e
que são iguais quando se cruzam. Isso \textbf{{desperdiça o pareamento}}: os intervalos
acima tratam cada modelo isoladamente. Dois modelos que erram quase as mesmas
questões podem ter intervalos sobrepostos e ainda assim diferir de forma clara. Para
comparar dois modelos, use a seção seguinte (intervalo da diferença) e o McNemar.
\end{{caixa}}
""")

# ---------------------------------------------------------------- 5
w(r"\section{Diferença de acurácia entre pares de modelos (\textit{bootstrap} pareado)}")
w(rf"""
Para cada par de modelos, calcula-se a diferença (acurácia do modelo A menos a do
modelo B), e o \textit{{bootstrap}} dá um intervalo para essa diferença. É
\textbf{{pareado}} porque, em cada uma das 10.000 réplicas, os dois modelos são
avaliados \textbf{{nas mesmas questões sorteadas}}; a diferença é calculada dentro da
réplica.

\textbf{{Como ler.}} Se o intervalo \textbf{{não contém o zero}}, a diferença é
consistente: o modelo A fica acima do B em praticamente todas as réplicas. Se
\textbf{{contém o zero}}, os dados são compatíveis com nenhuma diferença.

Com {len(modelos)} modelos há $\binom{{{len(modelos)}}}{{2}} = {M}$ pares. Em todos, o
modelo A é o de maior acurácia média. As diferenças estão em pontos percentuais.
""")
w(r"\begin{center}\small\begin{tabular}{llrrc}\toprule")
w(r"Modelo A & Modelo B & Diferença (p.p.) & IC 95\% (p.p.) & Contém zero? \\\midrule")
for k, r in bd.items():
    cz = k in contem_zero
    cor = r"\rowcolor{destaque}" if cz else ""
    w(rf"{cor}{k[0]} & {k[1]} & {pct(r['diferenca_media_execucoes'], 2)} & "
      rf"{pct(r['ic95_inf'], 2)} a {pct(r['ic95_sup'], 2)} & {'sim' if cz else 'não'} \\")
w(r"\bottomrule\end{tabular}\end{center}")
w(rf"""
As linhas destacadas são os {len(contem_zero)} pares cujo intervalo contém o zero:
{pares_txt(contem_zero)}.

\begin{{caixa}}{{Limite desta tabela}}
Estes {M} intervalos \textbf{{não são corrigidos}} para o fato de serem {M}
comparações (ver a Seção \ref{{sec:holm}}). Eles servem para mostrar o
\textbf{{tamanho}} de cada diferença e a sua incerteza. A decisão formal sobre quais
pares diferem é a do McNemar com Holm.
\end{{caixa}}
""")

# ---------------------------------------------------------------- 6
gl = q["gl"]
w(r"\section{Teste global: Q de Cochran}")
w(rf"""
\subsection{{A pergunta}}

Antes de comparar modelos dois a dois, faz-se uma pergunta única: \textit{{os
{q['n_modelos']} modelos têm todos a mesma proporção de acertos?}} Essa é a hipótese
nula do teste.

\subsection{{O que é o Q}}

O teste usa a tabela de {N} questões por {q['n_modelos']} modelos, com 1 onde o modelo
acertou (pelo voto da maioria) e 0 onde errou. O $Q$ é um número que resume
\textbf{{o quanto os totais de acerto dos modelos se afastam uns dos outros}}, em
relação ao que se esperaria por acaso se todos fossem igualmente bons:

\[
Q = \frac{{(k-1)\left(k\sum_j C_j^2 - T^2\right)}}{{kT - \sum_i R_i^2}}
\]

em que $k$ é o número de modelos, $C_j$ o total de acertos do modelo $j$, $R_i$ o
número de modelos que acertaram a questão $i$ e $T$ o total de acertos na tabela.
Não é preciso decorar a fórmula; o que importa é:

\begin{{itemize}}
\item Se todos os modelos acertassem a mesma quantidade, $Q$ seria \textbf{{zero}}.
\item Quanto mais os totais diferem, \textbf{{maior}} o $Q$.
\item Questões que todos acertam ou todos erram não contribuem: elas não distinguem
  ninguém.
\end{{itemize}}

Os totais de acerto que entram no cálculo (de {N} questões):
{"; ".join(f"{m}: {round(maioria[m] * N)}" for m in modelos)}.

\subsection{{Graus de liberdade e o valor de corte}}

Se a hipótese nula for verdadeira, o $Q$ segue uma distribuição conhecida, a
\textbf{{qui-quadrado}}, cujo formato depende dos \textbf{{graus de liberdade}}: aqui,
o número de modelos menos 1, ou seja, {gl}. Essa distribuição diz que valores de $Q$
são comuns por puro acaso e quais são raros.

\begin{{center}}
\begin{{tabular}}{{lr}}
\toprule
Com {gl} graus de liberdade, por acaso o $Q$ só passa de\ldots & em\ldots \\
\midrule
12,59 & 5\% das vezes ($\alpha = 0{{,}}05$) \\
16,81 & 1\% das vezes \\
22,46 & 0,1\% das vezes \\
\bottomrule
\end{{tabular}}
\end{{center}}

Portanto, o \textbf{{valor de corte}} é \textbf{{12,59}}: com $Q$ abaixo disso, a
igualdade entre os modelos \textbf{{não seria rejeitada}}; acima, é rejeitada.

\subsection{{Resultado}}

\begin{{center}}
\begin{{tabular}}{{rrrrr}}
\toprule
Questões & Modelos & $Q$ & Graus de liberdade & p-valor \\
\midrule
{q['n_questoes']} & {q['n_modelos']} & {num(q['q'], 2)} & {gl} & {pval(q['p_valor'])} \\
\bottomrule
\end{{tabular}}
\end{{center}}

\textbf{{Como ler.}} O $Q$ observado, {num(q['q'], 2)}, é cerca de
{round(q['q'] / 12.59)} vezes o valor de corte. A igualdade foi rejeitada
\textbf{{por margem enorme}}, não por pouco. O p-valor, {pval(q['p_valor'])}, é a
probabilidade de obter um $Q$ desse tamanho ou maior se os modelos fossem de fato
iguais: um número com mais de 140 zeros depois da vírgula, na prática zero.

\begin{{caixa}}{{O que o Q diz e o que não diz}}
Ele diz que \textbf{{pelo menos um}} modelo tem proporção de acertos diferente dos
demais. Ele \textbf{{não diz qual}}, nem quantos, nem de quanto é a diferença. Para
saber quais pares diferem, é preciso o McNemar.
\end{{caixa}}
""")

# ---------------------------------------------------------------- 7
ex = ("Gemini 3.6 Flash", "DeepSeek Flash")
e = mc[ex]
w(r"\section{Comparação par a par: McNemar exato com correção de Holm}\label{sec:holm}")
w(rf"""
\subsection{{A ideia do McNemar}}

Para um par de modelos A e B, cada uma das {N} questões cai em um de quatro casos
(pelo voto da maioria):

\begin{{center}}
\begin{{tabular}}{{lcc}}
\toprule
 & B acertou & B errou \\
\midrule
A acertou & os dois acertaram & \textbf{{só A acertou}} \\
A errou & \textbf{{só B acertou}} & os dois erraram \\
\bottomrule
\end{{tabular}}
\end{{center}}

As questões em que os dois concordam (ambos acertam ou ambos erram) \textbf{{não
ajudam a decidir quem é melhor}}. O teste olha só para as \textbf{{discordantes}}: as
que só A acertou e as que só B acertou. Esses dois números são \textbf{{contagens de
questões}}, por isso são inteiros.

Se os dois modelos fossem equivalentes, uma questão discordante teria a mesma
chance de cair para um lado ou para o outro, como uma moeda honesta: as discordantes
se dividiriam mais ou menos meio a meio. O teste calcula a probabilidade de uma
divisão \textbf{{tão desigual quanto a observada, ou mais}}, acontecer por acaso com
uma moeda honesta. Essa probabilidade é o p-valor.

\textbf{{``Exato''}} significa que essa probabilidade é calculada diretamente pela
distribuição binomial (a da moeda), sem aproximação. Isso importa quando há poucas
discordantes, que é o caso dos modelos do topo.

\textbf{{Relação com a diferença de acurácia.}} A diferença entre as acurácias pela
maioria de A e B é exatamente (só A $-$ só B) dividido por {N}. No par
{ex[0]} $\times$ {ex[1]}: ({e['so_a']} $-$ {e['so_b']}) / {N} =
{pct((e['so_a'] - e['so_b']) / N, 2)} p.p., que é a distância entre
{pct(e['acuracia_maioria_a'], 2)}\% e {pct(e['acuracia_maioria_b'], 2)}\%.

\subsection{{Por que corrigir: o problema das múltiplas comparações}}

Um teste isolado com $\alpha = 0{{,}}05$ tem 5\% de chance de apontar uma diferença
que não existe. Fazendo {M} testes, a chance de \textbf{{pelo menos um}} alarme falso
pode chegar a $1 - 0{{,}}95^{{{M}}} \approx {pct(1 - 0.95 ** M, 0)}\%$. A correção
torna cada teste mais exigente para que a chance de algum alarme falso
\textbf{{no conjunto dos {M}}} volte a ser de 5\%.

\subsection{{Como a correção de Holm funciona}}

\begin{{enumerate}}
\item Ordenam-se os {M} p-valores do menor para o maior.
\item O menor é multiplicado por {M}, o segundo por {M - 1}, o terceiro por {M - 2}, e
  assim por diante, até o maior, multiplicado por 1.
\item Um p ajustado nunca pode ser menor que o do par anterior na ordenação (se
  for, recebe o valor do anterior) nem passar de 1.
\item O resultado é o \textbf{{p ajustado}}. O par é significativo se o p ajustado
  for menor que 0,05.
\end{{enumerate}}

Holm é preferido a Bonferroni (que multiplica todos por {M}) porque controla o mesmo
erro com mais poder de detectar diferenças reais.

\subsection{{Resultado: os {M} pares}}

Na tabela, ``Pos.'' é a posição do par na ordenação dos p-valores (1 = menor) e
``$\times$'' é o multiplicador de Holm correspondente ({M} $-$ Pos. $+$ 1).
""")
w(r"\begin{center}\scriptsize\setlength{\tabcolsep}{3.5pt}\begin{tabular}{llrrrrrrcrc}\toprule")
w(r"Modelo A & Modelo B & Maioria & Maioria & Só A & Só B & p bruto & Pos. & $\times$ & p ajustado & Signi- \\")
w(r" & & A (\%) & B (\%) & acertou & acertou & & & & (Holm) & ficativo? \\\midrule")
for k, r in mc.items():
    cor = "" if r["significativo"] else r"\rowcolor{destaque}"
    w(rf"{cor}{k[0]} & {k[1]} & {pct(r['acuracia_maioria_a'], 2)} & {pct(r['acuracia_maioria_b'], 2)} & "
      rf"{r['so_a']} & {r['so_b']} & {pval(r['p_valor'])} & {posicao[k]} & {M - posicao[k] + 1} & "
      rf"{pval(r['p_holm'])} & {'sim' if r['significativo'] else 'não'} \\")
w(r"\bottomrule\end{tabular}\end{center}")
n_sig = M - len(nao_sig)
w(rf"""
\textbf{{{n_sig} dos {M} pares são significativos.}} As linhas destacadas são os
{len(nao_sig)} que não são.

\subsection{{Três exemplos lidos por extenso}}
""")
for k, coment in [
    (("Gemini 3.6 Flash", "GPT-5.6 Sol"),
     "A divisão é praticamente meio a meio. Não há nenhuma evidência de diferença entre os dois."),
    (ex,
     "A divisão é desigual. O p bruto, sozinho, seria significativo. Mas este p-valor "
     "é o {pos}º menor dos {M}, então é multiplicado por {mult} e passa a {ph}, um fio "
     "acima de 0,05. Formalmente, não é significativo: é um caso limítrofe."),
    (("Gemini 3.6 Flash", "GPT-4o mini"),
     "A divisão é extremamente desigual. Mesmo multiplicado pelo fator de Holm, o "
     "p-valor continua praticamente zero."),
]:
    r = mc[k]
    coment = coment.format(pos=posicao[k], M=M, mult=M - posicao[k] + 1, ph=pval(r["p_holm"]))
    w(rf"""\textbf{{{k[0]} $\times$ {k[1]}.}} Houve {r['so_a'] + r['so_b']} questões
discordantes: {r['so_a']} que só o {k[0]} acertou e {r['so_b']} que só o {k[1]}
acertou. p bruto = {pval(r['p_valor'])}; p ajustado = {pval(r['p_holm'])}. {coment}

""")

# ---------------------------------------------------------------- 8
w(r"\section{Leitura conjunta: os patamares}")
w(rf"""
Juntando o \textit{{bootstrap}} da diferença e o McNemar com Holm, os {len(modelos)}
modelos se organizam em quatro patamares.

\begin{{center}}
\begin{{tabular}}{{clr}}
\toprule
Patamar & Modelos & Acurácia média (\%) \\
\midrule
1 & Gemini 3.6 Flash, GPT-5.6 Sol & {pct(geral['Gemini 3.6 Flash']['acuracia_media_execucoes'])} e {pct(geral['GPT-5.6 Sol']['acuracia_media_execucoes'])} \\
2 & DeepSeek Flash, Kimi K2.6 & {pct(geral['DeepSeek Flash']['acuracia_media_execucoes'])} e {pct(geral['Kimi K2.6']['acuracia_media_execucoes'])} \\
3 & Claude Haiku 4.5, Sabiazinho-4 & {pct(geral['Claude Haiku 4.5']['acuracia_media_execucoes'])} e {pct(geral['Sabiazinho-4']['acuracia_media_execucoes'])} \\
4 & GPT-4o mini & {pct(geral['GPT-4o mini']['acuracia_media_execucoes'])} \\
\bottomrule
\end{{tabular}}
\end{{center}}

\begin{{itemize}}
\item \textbf{{Dentro de cada patamar}}, os dois modelos não se distinguem: p ajustado
  igual a 1 e intervalo da diferença contendo o zero.
\item \textbf{{Entre patamares}}, todas as diferenças são significativas, com uma
  exceção na fronteira entre o patamar 1 e o 2, descrita abaixo.
\end{{itemize}}

\subsection{{Onde os dois métodos concordam e onde divergem}}

O intervalo da diferença contém o zero em {len(contem_zero)} pares; o McNemar com
Holm não é significativo em {len(nao_sig)}. Eles divergem em {len(divergem)} par:
{pares_txt(divergem)}.

Nesse par, o intervalo da diferença é de
{pct(bd[ex]['ic95_inf'], 2)} a {pct(bd[ex]['ic95_sup'], 2)} p.p. (não contém o zero) e o p
bruto é {pval(mc[ex]['p_valor'])}, mas o p ajustado é {pval(mc[ex]['p_holm'])}. Não há
contradição, por dois motivos:

\begin{{itemize}}
\item O intervalo \textbf{{não é corrigido}} para as {M} comparações; o p ajustado é.
\item O intervalo usa a acurácia \textbf{{média das execuções}}; o McNemar usa a
  \textbf{{binarizada pela maioria}}.
\end{{itemize}}

Note também que o GPT-5.6 Sol, que tem acurácia praticamente igual à do Gemini 3.6
Flash, \textbf{{é}} significativamente melhor que o DeepSeek Flash (p ajustado
{pval(mc[('GPT-5.6 Sol', 'DeepSeek Flash')]['p_holm'])}). Isso reforça que o par
Gemini $\times$ DeepSeek deve ser descrito como \textbf{{limítrofe}}, e não como
``iguais''.

\subsection{{Tamanho das diferenças}}

Com {N} questões, o estudo detecta diferenças pequenas. Entre os patamares 1 e 2 a
distância é de cerca de 1,5 p.p.; entre 2 e 3, cerca de 3 p.p.; entre 3 e 4, cerca
de 10 p.p. A primeira é estatisticamente real, mas pequena na prática: em 100
questões, são uma ou duas a mais.
""")

# ---------------------------------------------------------------- 9
w(r"\section{Acurácia por área, com intervalo de confiança}")
w(rf"""
O mesmo \textit{{bootstrap}}, restrito às questões de cada área. Estes intervalos
são \textbf{{descritivos}}: não há teste entre modelos dentro de uma área nem
correção para o número de intervalos ({len(modelos) * 4}). Foram acrescentados como
revisão datada da ADR-010 (10/11/2026).

Valores em \%: acurácia média das execuções e, embaixo, o intervalo de 95\%.
""")
w(r"\begin{center}\small\begin{tabular}{l" + "c" * 4 + r"}\toprule")
w("Modelo & " + " & ".join(f"{a} ({n_area[a]} questões)" for a in areas) + r" \\\midrule")
for m in modelos:
    w(m + " & " + " & ".join(pct(por_area[(a, m)]["acuracia_media_execucoes"]) for a in areas) + r" \\")
    w(" & " + " & ".join(r"{\footnotesize " + ic(por_area[(a, m)]) + "}" for a in areas) + r" \\[3pt]")
w(r"\bottomrule\end{tabular}\end{center}")
pior = {m: min(areas, key=lambda a: por_area[(a, m)]["acuracia_media_execucoes"]) for m in modelos}
melhor = {m: max(areas, key=lambda a: por_area[(a, m)]["acuracia_media_execucoes"]) for m in modelos}
w(r"\textbf{O que se observa.}")
w(r"\begin{itemize}")
w(r"\item Área de menor acurácia de cada modelo: " +
  "; ".join(f"{m}: {pior[m]}" for m in modelos) + ".")
w(r"\item Área de maior acurácia de cada modelo: " +
  "; ".join(f"{m}: {melhor[m]}" for m in modelos) + ".")
s4 = por_area[("LC", "Sabiazinho-4")], por_area[("MT", "Sabiazinho-4")]
w(rf"""\item No Sabiazinho-4, LC ({pct(s4[0]['acuracia_media_execucoes'])}\%) e MT
({pct(s4[1]['acuracia_media_execucoes'])}\%) estão praticamente empatadas; não dá para dizer
qual é a pior.
\item O GPT-4o mini é o único com uma queda acentuada em Matemática
({pct(por_area[('MT', 'GPT-4o mini')]['acuracia_media_execucoes'])}\%).
\item Cada área tem entre {min(n_area.values())} e {max(n_area.values())} questões,
cerca de um quarto do corpus; por isso os intervalos são mais largos que os da
acurácia geral.
\end{{itemize}}""")

# ---------------------------------------------------------------- 10
w(r"\section{Acurácia por edição, com intervalo de confiança}")
w(rf"""
O mesmo \textit{{bootstrap}}, restrito às questões de cada edição e estratificado
por área dentro dela. Também \textbf{{descritivo}}, sem teste e sem correção
({len(modelos) * len(anos)} intervalos).

Cada edição tem cerca de {round(sum(n_ano.values()) / len(n_ano))} questões, um décimo
do corpus, então os intervalos são bem mais largos. Valores em \%: acurácia média
das execuções e, embaixo, o intervalo de 95\%.
""")
for bloco in (anos[:5], anos[5:]):
    w(r"\begin{center}\small\setlength{\tabcolsep}{5pt}\begin{tabular}{l" + "c" * len(bloco) + r"}\toprule")
    w("Modelo & " + " & ".join(f"{a} ({n_ano[a]})" for a in bloco) + r" \\\midrule")
    for m in modelos:
        w(m + " & " + " & ".join(pct(por_ano[(a, m)]["acuracia_media_execucoes"]) for a in bloco) + r" \\")
        w(" & " + " & ".join(r"{\footnotesize " + ic(por_ano[(a, m)]) + "}" for a in bloco) + r" \\[3pt]")
    w(r"\bottomrule\end{tabular}\end{center}")
larg = [r["ic95_sup"] - r["ic95_inf"] for r in d["bootstrap_acuracia_por_ano"]]
w(rf"""
{{\small Entre parênteses no cabeçalho, o número de questões da edição.}}

\begin{{caixa}}{{Cuidado ao interpretar tendências entre edições}}
\begin{{itemize}}
\item A largura dos intervalos por edição vai de {pct(min(larg))} a {pct(max(larg))} p.p.
  Diferenças de poucos pontos entre duas edições do mesmo modelo cabem dentro
  dessa incerteza.
\item Edições diferentes têm questões diferentes, de dificuldade diferente. Uma
  acurácia maior em uma edição pode refletir uma prova mais fácil, e não
  memorização ou contaminação dos dados de treinamento.
\item Intervalo que encosta em 100,0\% é um limite do método: quando o modelo erra
  muito poucas questões na edição, uma parte das réplicas sorteia só questões
  acertadas e o limite superior bate no teto. Não significa certeza de 100\%.
\item Nenhum teste foi feito sobre a evolução por edição. Qualquer afirmação de
  tendência no texto deve ser apresentada como observação descritiva.
\end{{itemize}}
\end{{caixa}}
""")

# ---------------------------------------------------------------- 11
w(r"\section{Consistência: estabilidade das respostas (ASR e ADR)}\label{sec:asr}")
w(rf"""
Daqui em diante o documento trata da \textbf{{consistência}}, a segunda dimensão da
pesquisa. Os parâmetros estão na ADR-011 (\texttt{{docs/architecture.md}}),
registrada antes do cálculo da entropia; o ASR de cada modelo já era conhecido,
porque sai junto com a acurácia.

{{\small \textbf{{Sobre as siglas.}} ``ADR-010'' e ``ADR-011'' são registros de decisão
do projeto (\textit{{architecture decision record}}). ``ADR'' sozinho, nesta parte, é
a \textit{{answer drift rate}}. São coisas diferentes com a mesma sigla.}}

\subsection{{O que é medido}}

Cada questão foi respondida 5 vezes pelo mesmo modelo, com o mesmo enunciado, em
sessões novas. Como o modelo sorteia o texto que gera, as 5 respostas podem não ser
iguais. A consistência mede \textbf{{o quanto elas variam}}.

\begin{{itemize}}
\item \textbf{{ASR}} (\textit{{answer stability rate}}): fração das questões em que o
  modelo deu \textbf{{a mesma resposta nas 5 execuções}}. Essas são as questões
  \textbf{{estáveis}}.
\item \textbf{{ADR}} (\textit{{answer drift rate}}): fração das questões em que pelo
  menos uma execução destoou. Essas são as \textbf{{instáveis}}. ADR $= 1 -$ ASR.
\item A consistência \textbf{{não olha o gabarito}}. Um modelo que erra a questão
  com a mesma alternativa nas 5 execuções é estável nela.
\item Resposta sem alternativa válida é uma \textbf{{categoria própria}}: quatro
  execuções com A e uma sem alternativa formam uma questão instável. Na acurácia,
  essa mesma resposta conta como erro.
\end{{itemize}}

\begin{{caixa}}{{O que esta consistência não é}}
As 5 execuções de uma questão foram feitas em sequência, não em dias diferentes. O
que se mede é a variação do \textbf{{sorteio}} do modelo, e não se ele muda de
resposta ao longo do tempo. Por isso o ASR daqui não é comparável, número a número,
com o de Onan et al., que espaçam as execuções.
\end{{caixa}}

\subsection{{Resultado}}

O intervalo de 95\% vem do mesmo \textit{{bootstrap}} da Seção 4, com as mesmas
questões sorteadas em cada réplica. ASR e ADR estão em proporção (de 0 a 1), como
na monografia.
""")
w(r"\begin{center}\small\begin{tabular}{lrrcrc}\toprule")
w(rf"Modelo & Estáveis (de {N}) & ASR & IC 95\% & ADR & IC 95\% \\\midrule")
for m in por_estab:
    a, b = cons[(m, "asr")], cons[(m, "adr")]
    w(rf"{m} & {N - instaveis[m]} & {num(a['valor'])} & {ic(a, num)} & {num(b['valor'])} & {ic(b, num)} \\")
w(r"\bottomrule\end{tabular}\end{center}")
c0, c6 = por_estab[0], por_estab[-1]
dist = {m: maioria[m] - geral[m]["acuracia_media_execucoes"] for m in modelos}
m_max, m_min = max(dist, key=dist.get), min(dist, key=dist.get)
w(rf"""
\textbf{{Como ler.}} O {c0} repetiu a mesma resposta em {N - instaveis[c0]} das {N}
questões (ASR {num(cons[(c0, 'asr')]['valor'])}) e oscilou em {instaveis[c0]}. O {c6}
oscilou em {instaveis[c6]}, quase uma a cada {round(N / instaveis[c6])} questões. O
intervalo do ADR é o do ASR espelhado, porque um é o complemento do outro.

A ordem dos modelos pela estabilidade é quase a mesma da acurácia. A estabilidade
também explica a distância entre as duas acurácias da Seção 3: um modelo que sempre
repete a resposta tem as duas iguais. A menor distância é a do {m_min}
({pct(dist[m_min], 2)} p.p.), um dos dois mais estáveis, e a maior é a do {m_max}
({pct(dist[m_max], 2)} p.p.), um dos menos estáveis. A relação não é exata, porque
depende de quantas questões instáveis ficam de cada lado do limite de 3 acertos.

\begin{{caixa}}{{Não há teste entre modelos na consistência}}
O anteprojeto prevê testes pareados só para a acurácia. Aqui cada modelo tem o seu
intervalo e nada mais: não há p-valor nem correção de Holm. Pode-se escrever que o
intervalo de um modelo fica inteiro acima do de outro, mas não que a diferença é
``estatisticamente significativa''.
\end{{caixa}}
""")

# ---------------------------------------------------------------- 12
w(r"\section{Entropia de Shannon das respostas}\label{sec:entropia}")
w(r"""
\subsection{Por que ir além do ASR}

O ASR só responde sim ou não: a questão é estável ou não é. Ele trata do mesmo jeito
uma questão em que uma única execução destoou e outra em que o modelo deu quatro
respostas diferentes. A entropia mede \textbf{o quanto} as respostas se espalharam.

\subsection{Padrões de repetição}

Antes da fórmula, vale olhar o que ela resume. As 5 respostas de uma questão formam
um \textbf{padrão de repetição}: quantas vezes apareceu cada resposta distinta, da
mais para a menos frequente. ``4-1'' é uma resposta 4 vezes e outra 1 vez (AAAAB);
``3-1-1'' é uma resposta 3 vezes e outras duas 1 vez cada (AAABC). Não importa quais
são as letras, só como elas se repartem. Com 5 execuções existem 7 padrões.

Número de questões de cada modelo em cada padrão:
""")
w(r"\begin{center}\small\begin{tabular}{l" + "r" * len(PADROES) + r"}\toprule")
w("Modelo & " + " & ".join(PADROES) + r" \\\midrule")
for m in por_estab:
    w(m + " & " + " & ".join(str(padroes[m][p]) for p in PADROES) + r" \\")
w(r"\bottomrule\end{tabular}\end{center}")
linhas_padroes = "\n".join(
    f"{p} & {ex_} & {num(h_bits(p))} & {num(h_bits(p) / log2(5))} " + r"\\" for p, ex_ in EXEMPLOS)
frac41 = {m: padroes[m].get("4-1", 0) / instaveis[m] for m in modelos}
tres = {m: sum(v for p, v in padroes[m].items() if p != "modelo" and p.count("-") >= 2) for m in modelos}
w(rf"""
\begin{{itemize}}
\item A coluna ``5'' são as questões estáveis, as mesmas do ASR.
\item A oscilação mais comum é a mais leve. O padrão 4-1 responde por
  {pct(min(frac41.values()), 0)}\% a {pct(max(frac41.values()), 0)}\% das questões
  instáveis, conforme o modelo.
\item Três ou mais respostas diferentes na mesma questão são raras:
  {"; ".join(f"{m}: {tres[m]}" for m in por_estab)}.
\item {"Nenhum modelo deu 5 respostas diferentes em uma mesma questão (o padrão 1-1-1-1-1 não ocorreu)." if "1-1-1-1-1" not in PADROES else "O padrão 1-1-1-1-1 (5 respostas diferentes) ocorreu."}
\end{{itemize}}

\subsection{{A entropia de uma questão}}

A entropia de Shannon transforma o padrão em um número:

\[
H = -\sum_{{i}} p_i \log_2 p_i
\]

em que $p_i$ é a fração das 5 execuções que deu a resposta $i$. O logaritmo em base
2 faz a unidade ser o \textbf{{bit}}.

\textbf{{Exemplo.}} No padrão 4-1, uma resposta tem $p = 4/5 = 0{{,}}8$ e a outra
$p = 1/5 = 0{{,}}2$:

\[
H = -(0{{,}}8 \log_2 0{{,}}8 + 0{{,}}2 \log_2 0{{,}}2)
  = 0{{,}}8 \times 0{{,}}322 + 0{{,}}2 \times 2{{,}}322 = {num(h_bits('4-1'))} \text{{ bit}}.
\]

\begin{{itemize}}
\item Se as 5 respostas são iguais, $p = 1$ e $\log_2 1 = 0$: a entropia é
  \textbf{{zero}}.
\item Se as 5 são diferentes, cada uma tem $p = 0{{,}}2$ e a entropia é
  $\log_2 5 \approx {num(log2(5), 2)}$ bits, o \textbf{{máximo}}.
\item Quanto mais repartidas as respostas, maior o valor. Por isso 3-2 fica acima de
  4-1, embora os dois tenham só duas respostas distintas.
\end{{itemize}}

\textbf{{Normalização.}} Divide-se a entropia pelo máximo, $\log_2 5$, e ela passa a
ir de \textbf{{0 a 1}}. Todos os valores de entropia deste documento são
normalizados. Esse máximo vale mesmo com a categoria ``sem alternativa'': 5
execuções dão no máximo 5 respostas distintas.

Como só existem 7 padrões, a entropia de uma questão só assume 7 valores:

\begin{{center}}
\begin{{tabular}}{{llrr}}
\toprule
Padrão & Exemplo & Entropia (bits) & Normalizada \\
\midrule
{linhas_padroes}
\bottomrule
\end{{tabular}}
\end{{center}}

\subsection{{Do valor por questão ao valor por modelo}}

Calcula-se a entropia de cada questão e depois tira-se a média por modelo, de duas
formas:

\begin{{itemize}}
\item \textbf{{Média geral}}: sobre as {N} questões. Como a maioria tem entropia
  zero, ela fica perto de zero.
\item \textbf{{Média entre as instáveis}}: só sobre as questões com entropia maior
  que zero. Mostra como o modelo se dispersa \textbf{{quando oscila}}.
\end{{itemize}}

As três medidas estão ligadas por uma conta exata:

\[
\text{{média geral}} = \text{{ADR}} \times \text{{média entre as instáveis}}.
\]

O ADR diz \textbf{{com que frequência}} o modelo oscila; a média entre as instáveis,
\textbf{{o quanto}} ele se espalha quando oscila; a média geral junta as duas coisas
em um número só.

\subsection{{Resultado}}
""")
w(r"\begin{center}\small\begin{tabular}{lrcrrc}\toprule")
w(r"Modelo & Média geral & IC 95\% & Instáveis & Média entre & IC 95\% \\")
w(r" & & & & as instáveis & \\\midrule")
for m in por_estab:
    a, b = cons[(m, "entropia_media")], cons[(m, "entropia_media_instaveis")]
    w(rf"{m} & {num(a['valor'])} & {ic(a, num)} & {b['n_questoes']} & {num(b['valor'])} & {ic(b, num)} \\")
w(r"\bottomrule\end{tabular}\end{center}")
mi = {m: cons[(m, "entropia_media_instaveis")]["valor"] for m in modelos}
mi_min, mi_max = min(mi, key=mi.get), max(mi, key=mi.get)
e0 = cons[(c0, "entropia_media")]
w(rf"""
\textbf{{Como ler.}} A média geral do {c0} é {num(e0['valor'])}: é o ADR
({num(cons[(c0, 'adr')]['valor'])}) vezes a média entre as instáveis
({num(mi[c0])}). Nas {instaveis[c0]} questões em que ele oscilou, a entropia média
foi {num(mi[c0])}, entre o valor do padrão 4-1 ({num(h_bits('4-1') / log2(5))}) e o do
3-2 ({num(h_bits('3-2') / log2(5))}).

\textbf{{O que se observa.}}
\begin{{itemize}}
\item A média geral ordena os modelos como o ADR. Ela acrescenta pouco ao que o ADR
  já mostra.
\item A média entre as instáveis varia pouco: de {num(mi[mi_min])} ({mi_min}) a
  {num(mi[mi_max])} ({mi_max}). Os modelos diferem muito em \textbf{{quantas}}
  questões oscilam ({instaveis[c0]} a {instaveis[c6]}) e pouco em \textbf{{como}}
  oscilam.
\item O {mi_max} é o único um pouco acima dos demais: além de oscilar em mais
  questões, é o que mais vezes dá três ou mais respostas diferentes.
\end{{itemize}}

\begin{{caixa}}{{Cuidados com a média entre as instáveis}}
\begin{{itemize}}
\item Ela \textbf{{nunca fica abaixo de {num(h_bits('4-1') / log2(5))}}}, o valor do
  padrão 4-1. A escala útil vai de {num(h_bits('4-1') / log2(5))} a 1, e não de 0 a 1.
\item Cada modelo tem o seu conjunto de questões instáveis. A comparação entre
  modelos não é sobre as mesmas questões, ao contrário da acurácia.
\item Leia sempre junto com o ADR ou com o número de instáveis. Uma média alta sobre
  poucas questões pesa pouco.
\item No \textit{{bootstrap}}, cada réplica divide a soma das entropias pelo número
  de questões instáveis que ela sorteou.
\end{{itemize}}
\end{{caixa}}

\begin{{caixa}}{{Limite de medir com 5 execuções}}
Com 5 execuções, a entropia de uma questão é uma estimativa grosseira (só 7 valores
possíveis) e \textbf{{subestima}} a dispersão real: uma questão em que o modelo
erraria 1 vez em 20 quase sempre aparece como estável. O efeito é o mesmo para
todos os modelos, então a comparação entre eles vale; o valor absoluto depende do
número de execuções e não deve ser comparado com estudos que usam outro número.
\end{{caixa}}
""")

# ---------------------------------------------------------------- 13
w(r"\section{Consistência por área e por edição}\label{sec:recortes}")
w(rf"""
As mesmas medidas, restritas às questões de cada recorte, com o mesmo
\textit{{bootstrap}}. Como na acurácia, são intervalos \textbf{{descritivos}}.

\subsection{{Por área}}

ADR de cada modelo em cada área e, embaixo, o intervalo de 95\%.
""")
for metrica, titulo in (("adr", None), ("entropia_media", "Entropia média geral (normalizada) e, embaixo, o intervalo de 95\\%.")):
    if titulo:
        w(titulo)
    w(r"\begin{center}\small\begin{tabular}{l" + "c" * 4 + r"}\toprule")
    w("Modelo & " + " & ".join(f"{a} ({n_area[a]} questões)" for a in areas) + r" \\\midrule")
    for m in por_estab:
        w(m + " & " + " & ".join(num(cons_area[(a, m, metrica)]["valor"]) for a in areas) + r" \\")
        w(" & " + " & ".join(r"{\footnotesize " + ic(cons_area[(a, m, metrica)], num) + "}" for a in areas) + r" \\[3pt]")
    w(r"\bottomrule\end{tabular}\end{center}")
mais_inst = {m: max(areas, key=lambda a: cons_area[(a, m, "adr")]["valor"]) for m in modelos}
menos_inst = {m: min(areas, key=lambda a: cons_area[(a, m, "adr")]["valor"]) for m in modelos}
inst_area = [cons_area[(a, m, "entropia_media_instaveis")]["n_questoes"] for a in areas for m in modelos]
w(r"\textbf{O que se observa.}")
w(r"\begin{itemize}")
w(r"\item Área em que cada modelo mais oscila: " + "; ".join(f"{m}: {mais_inst[m]}" for m in por_estab) + ".")
w(r"\item Área em que cada modelo menos oscila: " + "; ".join(f"{m}: {menos_inst[m]}" for m in por_estab) + ".")
w(rf"""\item O ADR mais alto é o do {c6} em MT
({num(cons_area[('MT', c6, 'adr')]['valor'])}): ele muda de resposta em mais de 4 a
cada 10 questões de Matemática.
\item A média entre as instáveis por área não está na tabela porque se apoia em
poucas questões: de {min(inst_area)} a {max(inst_area)} questões instáveis por modelo
e área. Ela está na saída do comando (\texttt{{bootstrap\_consistencia\_por\_area}}).
\end{{itemize}}

\subsection{{Por edição}}

ADR de cada modelo em cada edição e, embaixo, o intervalo de 95\%.
""")
for bloco in (anos[:5], anos[5:]):
    w(r"\begin{center}\small\setlength{\tabcolsep}{5pt}\begin{tabular}{l" + "c" * len(bloco) + r"}\toprule")
    w("Modelo & " + " & ".join(f"{a} ({n_ano[a]})" for a in bloco) + r" \\\midrule")
    for m in por_estab:
        w(m + " & " + " & ".join(num(cons_ano[(a, m, "adr")]["valor"]) for a in bloco) + r" \\")
        w(" & " + " & ".join(r"{\footnotesize " + ic(cons_ano[(a, m, "adr")], num) + "}" for a in bloco) + r" \\[3pt]")
    w(r"\bottomrule\end{tabular}\end{center}")
inst_ano = {m: [cons_ano[(a, m, "entropia_media_instaveis")]["n_questoes"] for a in anos] for m in modelos}
w(rf"""
{{\small Entre parênteses no cabeçalho, o número de questões da edição.}}

\begin{{caixa}}{{Cuidado ao interpretar a consistência por edição}}
\begin{{itemize}}
\item Cada edição tem cerca de {round(sum(n_ano.values()) / len(n_ano))} questões, e
  os modelos mais estáveis oscilam em pouquíssimas delas: o {c0} tem de
  {min(inst_ano[c0])} a {max(inst_ano[c0])} questões instáveis por edição. Uma
  questão a mais ou a menos muda o ADR da edição de forma visível.
\item Intervalo que encosta em 0,000 é o mesmo limite do método descrito na
  acurácia: parte das réplicas não sorteia nenhuma questão instável.
\item Nenhum teste foi feito sobre a evolução por edição. Não há base para afirmar
  que os modelos são mais estáveis em provas recentes ou antigas.
\item A entropia por edição está na saída do comando
  (\texttt{{bootstrap\_consistencia\_por\_ano}}), com a mesma ressalva.
\end{{itemize}}
\end{{caixa}}
""")

# ---------------------------------------------------------------- 14
w(r"\section{Guia para a redação}")
w(rf"""
\subsection{{Acurácia: o que os resultados sustentam}}

\begin{{itemize}}
\item Os {len(modelos)} modelos não têm o mesmo desempenho (Q de Cochran,
  $Q = {num(q['q'], 2)}$, {gl} graus de liberdade, $p < 0{{,}}001$).
\item {n_sig} das {M} comparações entre pares são significativas após a correção de
  Holm (McNemar exato, $\alpha = 0{{,}}05$).
\item Há três pares de modelos estatisticamente indistinguíveis: Gemini 3.6 Flash e
  GPT-5.6 Sol; DeepSeek Flash e Kimi K2.6; Claude Haiku 4.5 e Sabiazinho-4.
\item O Sabiazinho-4, modelo nacional, não se distingue do Claude Haiku 4.5 e fica
  significativamente abaixo dos quatro modelos dos patamares 1 e 2 e acima do
  GPT-4o mini.
\item O GPT-4o mini fica significativamente abaixo de todos os outros, a cerca de
  10 p.p. do patamar anterior.
\end{{itemize}}

\subsection{{Acurácia: o que evitar}}

\begin{{itemize}}
\item Dizer que dois modelos ``são iguais'' ou ``têm o mesmo desempenho''. Diga que
  ``não foi observada diferença estatisticamente significativa''.
\item Dizer que o Gemini 3.6 Flash ``é igual'' ao DeepSeek Flash. O par é limítrofe
  (p ajustado {pval(mc[ex]['p_holm'])}).
\item Citar uma acurácia sem dizer se é a média das execuções ou a da maioria.
\item Comparar modelos dentro de uma área ou de uma edição como se houvesse teste.
  Ali só há intervalos descritivos.
\item Tratar ``significativo'' como sinônimo de ``importante''. Informe sempre o
  tamanho da diferença.
\item Generalizar para ``o ENEM''. O corpus é textual: exclui questões que dependem
  de imagem (salvo as que entram pela descrição das provas adaptadas) e os itens de
  espanhol.
\end{{itemize}}

\subsection{{Acurácia: pontos que o texto da monografia ainda não cobre}}

\begin{{itemize}}
\item O Q de Cochran não é mencionado na fundamentação nem na metodologia.
\item O texto não diz que o McNemar é o exato (binomial) nem por quê.
\item O voto da maioria não é definido; a monografia só define a acurácia no nível
  de execução.
\item O nível de significância ($\alpha = 0{{,}}05$) e os parâmetros do
  \textit{{bootstrap}} (10.000 réplicas, percentil, semente 0, reamostragem de
  questões) não estão no texto.
\end{{itemize}}

\subsection{{Acurácia: modelo de frase para reportar}}

\begin{{caixa}}{{Exemplo}}
``A acurácia do {modelos[0]} foi de {pct(g0['acuracia_media_execucoes'])}\% (IC 95\%:
{pct(g0['ic95_inf'])} a {pct(g0['ic95_sup'])}), estimada sobre a média das cinco execuções,
com intervalo por \textit{{bootstrap}} estratificado por área. O teste Q de Cochran
rejeitou a hipótese de igualdade entre os {len(modelos)} modelos ($Q = {num(q['q'], 2)}$;
{gl} graus de liberdade; $p < 0{{,}}001$). Nas comparações par a par pelo teste exato
de McNemar, com correção de Holm, {n_sig} dos {M} pares apresentaram diferença
significativa.''
\end{{caixa}}

É convenção escrever $p < 0{{,}}001$ em vez do valor exato quando ele é muito
pequeno.

\subsection{{Consistência: o que os resultados sustentam}}

\begin{{itemize}}
\item O ASR vai de {num(cons[(c6, 'asr')]['valor'])} ({c6}) a
  {num(cons[(c0, 'asr')]['valor'])} ({c0}). A ordem dos modelos pela estabilidade é
  quase a mesma da acurácia.
\item Quando um modelo oscila, o mais comum é uma única execução destoar: o padrão
  4-1 responde por {pct(min(frac41.values()), 0)}\% a {pct(max(frac41.values()), 0)}\%
  das questões instáveis, conforme o modelo.
\item A entropia média entre as questões instáveis fica entre {num(mi[mi_min])} e
  {num(mi[mi_max])} para todos os modelos. Eles se distinguem pela frequência com
  que oscilam, e pouco pela dispersão quando oscilam.
\item Por área, o maior ADR é o do {c6} em Matemática
  ({num(cons_area[('MT', c6, 'adr')]['valor'])}).
\end{{itemize}}

\subsection{{Consistência: o que evitar}}

\begin{{itemize}}
\item Dizer que um modelo é ``significativamente'' mais consistente que outro. Não
  há teste na consistência, só intervalos.
\item Tratar consistência como qualidade. Um modelo pode ser estável na alternativa
  errada.
\item Citar a entropia sem dizer que é normalizada e qual é o máximo
  ($\log_2 5 \approx 2{{,}}32$ bits).
\item Citar a média entre as instáveis sem o ADR ou o número de questões instáveis.
\item Chamar o resultado de consistência ``temporal'' ou comparar o ASR com o de
  estudos que espaçam as execuções.
\end{{itemize}}

\subsection{{Consistência: pontos que o texto da monografia ainda não cobre}}

\begin{{itemize}}
\item A monografia cita a entropia de Shannon, mas não diz a base do logaritmo, a
  normalização por $\log_2 5$ nem que há duas médias (geral e entre as instáveis).
\item Os padrões de repetição e os intervalos de confiança de ASR, ADR e entropia
  não aparecem no texto.
\item O anteprojeto e a monografia prometem a probabilidade média da alternativa
  escolhida (\textit{{logprobs}}). Ela não foi coletada e precisa sair do texto ou
  entrar como limitação.
\end{{itemize}}

\subsection{{Consistência: modelo de frase para reportar}}

\begin{{caixa}}{{Exemplo}}
``O {c0} deu a mesma resposta nas cinco execuções em
{pct(cons[(c0, 'asr')]['valor'])}\% das questões (ASR = {num(cons[(c0, 'asr')]['valor'])};
IC 95\%: {ic(cons[(c0, 'asr')], num)}). Nas {instaveis[c0]} questões em que oscilou, a
entropia de Shannon média das respostas, normalizada pelo máximo de $\log_2 5$
bits, foi de {num(mi[c0])} (IC 95\%: {ic(cons[(c0, 'entropia_media_instaveis')], num)}),
próxima do valor de uma única execução divergente
({num(h_bits('4-1') / log2(5))}).''
\end{{caixa}}
""")

# ---------------------------------------------------------------- 15
w(r"\section{Como reproduzir}")
w(r"""
Os números deste documento saem do banco de dados da coleta, por um único comando
executado na raiz do repositório do \textit{benchmark}:

\begin{center}
\texttt{.venv/bin/python scripts/estatisticas.py -{}-inferencia}
\end{center}

Com \texttt{-{}-formato csv} ou \texttt{-{}-formato json}, a mesma saída vem em formato
de máquina. O cálculo está em funções puras de \texttt{scripts/estatisticas.py}, com
testes em \texttt{tests/test\_estatisticas.py} que conferem cada estatística contra
valores calculados à mão. As decisões estão nas ADR-010 e ADR-011, em
\texttt{docs/architecture.md}.

\begin{center}
\footnotesize
\begin{tabular}{ll}
\toprule
Seção da saída & Onde está neste documento \\
\midrule
\texttt{acuracia\_geral} & Seção 3 \\
\texttt{bootstrap\_acuracia} & Seção 4 \\
\texttt{bootstrap\_diferenca\_pares} & Seção 5 \\
\texttt{cochran\_q} & Seção 6 \\
\texttt{mcnemar\_holm} & Seção 7 \\
\texttt{acuracia\_por\_area}, \texttt{bootstrap\_acuracia\_por\_area} & Seção 9 \\
\texttt{bootstrap\_acuracia\_por\_ano} & Seção 10 \\
\texttt{answer\_stability\_rate}, \texttt{bootstrap\_consistencia} & Seção \ref{sec:asr} \\
\texttt{padroes\_resposta}, \texttt{entropia\_respostas} & Seção \ref{sec:entropia} \\
\texttt{bootstrap\_consistencia\_por\_area}, \texttt{bootstrap\_consistencia\_por\_ano} & Seção \ref{sec:recortes} \\
\bottomrule
\end{tabular}
\end{center}
\end{document}
""")

open(saida, "w").write("\n".join(L))
print("nao_sig", nao_sig, "contem_zero", contem_zero, "divergem", divergem)
print("pior", pior, "melhor", melhor)
print({m: round(maioria[m] - geral[m]["acuracia_media_execucoes"], 4) for m in modelos})
