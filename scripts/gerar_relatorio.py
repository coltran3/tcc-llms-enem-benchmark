"""Gera o .tex do relatório de estudo a partir do JSON de estatisticas.py --inferencia."""
import json
import sys
from math import floor, log10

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
\title{\textbf{Análise estatística de acurácia}\\[4pt]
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
do que os dados mostrassem.

\subsection{{Os dados}}

\begin{{itemize}}
\item \textbf{{{len(modelos)} modelos}}: {", ".join(modelos)}.
\item \textbf{{{N} questões}} do ENEM, edições de {anos[0]} a {anos[-1]}, todas respondidas por todos os modelos.
\item \textbf{{5 execuções}} de cada questão por modelo, na temperatura padrão da API.
  São {N} $\times$ 5 = {N * 5} respostas por modelo e {N * 5 * len(modelos)} no total.
\item A coleta está completa: nenhum par (questão, modelo) tem menos de 5 execuções.
\item Resposta sem alternativa válida conta como \textbf{{erro}}. Isso só ocorreu em
  10 execuções, todas do Kimi K2.6.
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
w(r"\section{Saída descritiva que acompanha a análise}")
w(r"""
O mesmo comando imprime também a taxa de estabilidade das respostas (ASR), que
pertence à etapa de consistência e não a esta, mas ajuda a entender por que as duas
acurácias diferem. ASR é a fração de questões em que o modelo deu a mesma
alternativa nas 5 execuções; ADR é o complemento.
""")
w(r"\begin{center}\begin{tabular}{lrrr}\toprule")
w(r"Modelo & Questões & ASR & ADR \\\midrule")
for m in sorted(modelos, key=lambda m: -asr[m]["asr"]):
    w(rf"{m} & {asr[m]['n_questoes']} & {num(asr[m]['asr'])} & {num(asr[m]['adr'])} \\")
w(r"\bottomrule\end{tabular}\end{center}")
dist = {m: maioria[m] - geral[m]["acuracia_media_execucoes"] for m in modelos}
m_max, m_min = max(dist, key=dist.get), min(dist, key=dist.get)
w(rf"""
A ordem dos modelos pela estabilidade é quase a mesma da acurácia. A estabilidade
também explica a distância entre as duas acurácias da Seção 3: um modelo que sempre
repete a resposta tem as duas iguais. A menor distância é a do {m_min}
({pct(dist[m_min], 2)} p.p.), um dos dois mais estáveis, e a maior é a do {m_max}
({pct(dist[m_max], 2)} p.p.), um dos menos estáveis. A relação não é exata, porque
depende de quantas questões instáveis ficam de cada lado do limite de 3 acertos.
""")

# ---------------------------------------------------------------- 12
w(r"\section{Guia para a redação}")
w(rf"""
\subsection{{O que os resultados sustentam}}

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

\subsection{{O que evitar}}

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

\subsection{{Pontos que o texto da monografia ainda não cobre}}

\begin{{itemize}}
\item O Q de Cochran não é mencionado na fundamentação nem na metodologia.
\item O texto não diz que o McNemar é o exato (binomial) nem por quê.
\item O voto da maioria não é definido; a monografia só define a acurácia no nível
  de execução.
\item O nível de significância ($\alpha = 0{{,}}05$) e os parâmetros do
  \textit{{bootstrap}} (10.000 réplicas, percentil, semente 0, reamostragem de
  questões) não estão no texto.
\end{{itemize}}

\subsection{{Modelo de frase para reportar}}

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
""")

# ---------------------------------------------------------------- 13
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
valores calculados à mão. As decisões estão na ADR-010, em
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
\texttt{answer\_stability\_rate} & Seção 11 \\
\bottomrule
\end{tabular}
\end{center}
\end{document}
""")

open(saida, "w").write("\n".join(L))
print("nao_sig", nao_sig, "contem_zero", contem_zero, "divergem", divergem)
print("pior", pior, "melhor", melhor)
print({m: round(maioria[m] - geral[m]["acuracia_media_execucoes"], 4) for m in modelos})
