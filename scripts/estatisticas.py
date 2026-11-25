#!/usr/bin/env python3
"""
Etapa 5 da POC: calcula as estatísticas iniciais sobre as respostas (ADR-007).

Lê uma única vez do Postgres (``vw_resposta_avaliada`` ⋈ ``vw_questao``) um
*long frame* — uma linha por execução — e calcula em pandas:
  * acurácia geral (por modelo);
  * acurácia por área (modelo × LC/CH/CN/MT);
  * answer stability rate (ASR) — definição de Onan2026;
  * entropia de Shannon das respostas de cada questão e os padrões de repetição
    (ADR-011).

Com ``--inferencia``, calcula também o bloco da ADR-010: intervalos de 95% por
bootstrap estratificado por área (acurácia de cada modelo, geral, por área e por
edição, e diferença entre pares),
Q de Cochran e McNemar exato com correção de Holm sobre os pares de modelos, e os
intervalos das medidas de consistência (ADR-011), geral, por área e por edição.

O SQL é só a fronteira de extração; toda agregação é em pandas. O script apenas lê
o banco (não escreve).

Uso:
    python scripts/estatisticas.py                       # tabelas no terminal
    python scripts/estatisticas.py --area MT --only 2025 # filtra área/ano
    python scripts/estatisticas.py --modelo "GPT-4o mini"
    python scripts/estatisticas.py --formato csv  > stats.csv   # saída p/ máquina
    python scripts/estatisticas.py --formato json > stats.json
    python scripts/estatisticas.py --inferencia          # + bootstrap, Q de Cochran, McNemar/Holm
    python scripts/estatisticas.py --dificeis            # + questões que a maioria dos modelos erra
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from itertools import combinations
from typing import Optional

import numpy as np
import pandas as pd
import psycopg
from dotenv import load_dotenv

# Carrega o .env da raiz (DATABASE_URL); env já presente tem precedência.
load_dotenv()

LOG = logging.getLogger("estatisticas")

# Colunas do long frame extraído — fixadas para um frame vazio ainda ter colunas
# (senão o groupby a jusante quebraria).
COLUNAS = [
    "ano", "area", "numero", "questao_id", "modelo",
    "numero_execucao", "letra_escolhida", "cadeia_raciocinio", "acerto",
]


# --- Extração (única fronteira com o banco) ----------------------------------


def resolver_modelos(cur, filtros: Optional[list[str]]) -> Optional[list[int]]:
    """Resolve filtros de modelo (nome ou código, case-insensitive) para ids.
    Devolve None se não há filtro (= os principais). Levanta ValueError se algum não casar."""
    if not filtros:
        return None
    cur.execute("SELECT id, nome, codigo FROM modelo ORDER BY nome")
    todos = cur.fetchall()
    por_chave: dict[str, int] = {}
    for mid, nome, ident in todos:
        por_chave[nome.lower()] = mid
        por_chave[ident.lower()] = mid
    ids, ausentes = [], []
    for f in filtros:
        mid = por_chave.get(f.lower())
        (ausentes if mid is None else ids).append(f if mid is None else mid)
    if ausentes:
        disp = ", ".join(f"{nome} ({ident})" for _, nome, ident in todos)
        raise ValueError(f"modelo(s) não encontrado(s): {', '.join(ausentes)}. Disponíveis: {disp}")
    return ids


def extrair_respostas(cur, *, fase: str, anos: Optional[list[int]] = None,
                      area: Optional[str] = None,
                      modelo_ids: Optional[list[int]] = None) -> pd.DataFrame:
    """Long frame (1 linha/execução) a partir das views de avaliação e de questão.
    ``acerto`` já vem derivado da view (resposta inválida conta como erro)."""
    sql = [
        "SELECT vq.ano, vq.area_codigo AS area, vq.numero, rav.questao_id,",
        "       m.nome AS modelo, rav.numero_execucao,",
        "       rav.letra_escolhida, rav.cadeia_raciocinio, rav.acerto",
        "FROM   vw_resposta_avaliada rav",
        "JOIN   modelo     m  ON m.id = rav.modelo_id",
        "JOIN   vw_questao vq ON vq.questao_id = rav.questao_id",
        "WHERE  rav.fase = %(fase)s",
    ]
    params: dict = {"fase": fase}
    if anos:
        sql.append("AND vq.ano = ANY(%(anos)s)")
        params["anos"] = list(anos)
    if area:
        sql.append("AND vq.area_codigo = %(area)s")
        params["area"] = area.upper()
    if modelo_ids:
        sql.append("AND m.id = ANY(%(modelo_ids)s)")
        params["modelo_ids"] = list(modelo_ids)
    else:
        # A condição com raciocínio só entra pedida pelo nome (--modelo).
        sql.append("AND m.principal")
    sql.append("ORDER BY vq.ano, vq.area_codigo, vq.numero, m.nome, rav.numero_execucao")
    cur.execute("\n".join(sql), params)
    return pd.DataFrame(cur.fetchall(), columns=COLUNAS)


# --- Métricas (funções puras sobre o DataFrame, testáveis sem banco) ---------


def acuracia_geral(df: pd.DataFrame) -> pd.DataFrame:
    """Acurácia por modelo: média de ``acerto`` no nível de execução."""
    g = df.groupby("modelo", as_index=False).agg(
        n_execucoes=("acerto", "size"),
        acuracia=("acerto", "mean"),
    )
    return g.sort_values("acuracia", ascending=False, ignore_index=True)


def acuracia_por_area(df: pd.DataFrame) -> pd.DataFrame:
    """Acurácia por modelo × área (LC/CH/CN/MT)."""
    g = df.groupby(["modelo", "area"], as_index=False).agg(
        n_execucoes=("acerto", "size"),
        acuracia=("acerto", "mean"),
    )
    return g.sort_values(["modelo", "area"], ignore_index=True)


SEM_LETRA = "-"
# log2(5) ≈ 2,32 bits: o máximo com 5 alternativas e também com 5 execuções, que
# dão no máximo 5 respostas distintas mesmo com a categoria "sem letra".
ENTROPIA_MAXIMA_BITS = float(np.log2(5))


def _entropia_do_padrao(padrao: str) -> float:
    k = np.array([int(x) for x in padrao.split("-")], dtype=float)
    p = k / k.sum()
    return float(abs(-(p * np.log2(p)).sum()) / ENTROPIA_MAXIMA_BITS)


def dispersao_por_questao(df: pd.DataFrame) -> pd.DataFrame:
    """Uma linha por (modelo, questão) com ao menos 2 execuções: ``n_exec``,
    ``padrao`` (quantas vezes cada resposta distinta apareceu, da mais para a menos
    frequente; "4-1" = uma letra 4 vezes e outra 1 vez), ``estavel`` (uma só
    resposta) e ``entropia`` (Shannon em base 2, dividida por log2(5): 0 a 1).

    Resposta sem letra válida é uma categoria própria, como no ASR."""
    chaves = ["modelo", "questao_id"]
    cont = (df.assign(letra=df["letra_escolhida"].fillna(SEM_LETRA))
            .groupby(chaves + ["letra"]).size().rename("k").reset_index()
            .sort_values(chaves + ["k"], ascending=[True, True, False]))
    por_q = cont.groupby(chaves, as_index=False).agg(
        n_exec=("k", "sum"),
        padrao=("k", lambda k: "-".join(map(str, k))),
    )
    por_q = por_q[por_q["n_exec"] >= 2]  # 1 só execução não tem o que ser "estável"
    return por_q.assign(
        estavel=~por_q["padrao"].str.contains("-"),
        entropia=por_q["padrao"].map(_entropia_do_padrao),
    )


def answer_stability_rate(df: pd.DataFrame) -> pd.DataFrame:
    """ASR (Onan2026): fração de questões em que TODAS as execuções deram a mesma
    alternativa. ADR (drift) = 1 − ASR. NULL (não respondeu) é categoria própria.

    ⚠ Difere de Onan2026: as execuções são consecutivas, não espaçadas no tempo —
    mede variância de amostragem, não *temporal consistency* (descartada: via API a
    causa de uma variação temporal não é identificável). Ver docs/architecture.md (ADR-007)."""
    por_q = dispersao_por_questao(df)
    asr = por_q.groupby("modelo", as_index=False).agg(
        n_questoes=("estavel", "size"),
        asr=("estavel", "mean"),
    )
    asr["adr"] = 1.0 - asr["asr"]
    return asr.sort_values("asr", ascending=False, ignore_index=True)


def entropia_respostas(df: pd.DataFrame) -> pd.DataFrame:
    """Entropia de Shannon normalizada (ADR-011), calculada por questão e agregada
    por modelo: a média sobre todas as questões e a média só entre as instáveis
    (entropia > 0), que é NaN para um modelo sem questão instável."""
    por_q = dispersao_por_questao(df)
    geral = por_q.groupby("modelo").agg(
        n_questoes=("entropia", "size"),
        entropia_media=("entropia", "mean"),
    )
    instaveis = por_q[~por_q["estavel"]].groupby("modelo").agg(
        n_instaveis=("entropia", "size"),
        entropia_media_instaveis=("entropia", "mean"),
    )
    res = geral.join(instaveis)
    res["n_instaveis"] = res["n_instaveis"].fillna(0).astype(int)
    return res.reset_index().sort_values("entropia_media", ignore_index=True)


def padroes_resposta(df: pd.DataFrame) -> pd.DataFrame:
    """Quantas questões de cada modelo caem em cada padrão de repetição ("5",
    "4-1", "3-2", ...), com os padrões da menor para a maior entropia."""
    por_q = dispersao_por_questao(df)
    tab = pd.crosstab(por_q["modelo"], por_q["padrao"])
    ordem = sorted(tab.columns, key=lambda p: (_entropia_do_padrao(p), p))
    return tab[ordem].rename_axis(columns=None).reset_index()


# --- Inferência (ADR-010; funções puras sobre o mesmo long frame) -------------

ALFA = 0.05
N_EXECUCOES = 5
# Voto da maioria: o modelo acerta a questão se acertou em pelo menos 3 das 5 execuções.
MIN_ACERTOS_MAIORIA = 3
REPLICAS_BOOTSTRAP = 10_000
# A mesma semente da coleta (executar_llms.py --semente).
SEMENTE_BOOTSTRAP = 0


def acertos_por_questao(df: pd.DataFrame) -> pd.DataFrame:
    """Matriz (area, questao_id) × modelo com o número de acertos nas 5 execuções.

    Levanta ValueError se algum par (questão, modelo) não tiver exatamente 5
    execuções: os testes pareados exigem o mesmo conjunto de questões para todos
    os modelos, e restringir o conjunto é decisão do usuário, não do script."""
    g = df.assign(acerto=df["acerto"].astype(int)).groupby(
        ["area", "questao_id", "modelo"])["acerto"].agg(["size", "sum"])
    n_exec = g["size"].unstack("modelo", fill_value=0)
    incompletos = int((n_exec != N_EXECUCOES).to_numpy().sum())
    if incompletos:
        raise ValueError(
            f"{incompletos} par(es) (questão, modelo) sem exatamente {N_EXECUCOES} "
            "execuções; a inferência exige a coleta completa para todos os modelos")
    return g["sum"].unstack("modelo").sort_index()


def _ordem_por_acuracia(acertos: pd.DataFrame) -> list[str]:
    """Modelos do mais ao menos acurado (empate pelo nome), para os pares saírem
    sempre como (melhor, pior)."""
    total = acertos.sum()
    return sorted(acertos.columns, key=lambda m: (-total[m], m))


def bootstrap_acuracia(df: pd.DataFrame, *, replicas: int = REPLICAS_BOOTSTRAP,
                       semente: int = SEMENTE_BOOTSTRAP,
                       ) -> tuple[pd.DataFrame, pd.DataFrame]:
    """IC de 95% (percentil) por bootstrap estratificado por área, reamostrando
    questões. Devolve (por modelo, por par de modelos).

    A acurácia aqui é a média sobre as 5 execuções. Todos os modelos e todas as
    diferenças usam as mesmas questões sorteadas em cada réplica (pareado)."""
    acertos = acertos_por_questao(df)
    modelos = _ordem_por_acuracia(acertos)
    media = acertos[modelos] / N_EXECUCOES
    rng = np.random.default_rng(semente)
    soma = np.zeros((replicas, len(modelos)))
    for _, bloco in media.groupby(level="area", sort=True):
        n = len(bloco)
        # Sortear n questões com reposição equivale a sortear quantas vezes cada uma
        # aparece (multinomial uniforme); evita materializar réplicas × n índices.
        vezes = rng.multinomial(n, np.full(n, 1.0 / n), size=replicas)
        soma += np.dot(vezes, bloco.to_numpy())
    reps = soma / len(media)
    pontual = media.mean().to_numpy()

    def ic(amostra: np.ndarray) -> tuple[float, float]:
        inf, sup = np.percentile(amostra, [2.5, 97.5])
        return float(inf), float(sup)

    por_modelo = pd.DataFrame([
        {"modelo": m, "n_questoes": len(media),
         "acuracia_media_execucoes": pontual[i],
         "ic95_inf": ic(reps[:, i])[0], "ic95_sup": ic(reps[:, i])[1]}
        for i, m in enumerate(modelos)
    ])
    por_par = pd.DataFrame([
        {"modelo_a": modelos[i], "modelo_b": modelos[j],
         "diferenca_media_execucoes": pontual[i] - pontual[j],
         "ic95_inf": ic(reps[:, i] - reps[:, j])[0],
         "ic95_sup": ic(reps[:, i] - reps[:, j])[1]}
        for i, j in combinations(range(len(modelos)), 2)
    ], columns=["modelo_a", "modelo_b", "diferenca_media_execucoes", "ic95_inf", "ic95_sup"])
    return por_modelo, por_par


def bootstrap_acuracia_por_grupo(df: pd.DataFrame, coluna: str, *,
                                replicas: int = REPLICAS_BOOTSTRAP,
                                semente: int = SEMENTE_BOOTSTRAP) -> pd.DataFrame:
    """IC de 95% da acurácia de cada modelo dentro de cada valor de ``coluna``
    (``area`` ou ``ano``): o mesmo bootstrap, restrito às questões do grupo.
    Descritivo: são intervalos, sem teste entre modelos nem correção de Holm."""
    partes = [
        bootstrap_acuracia(sub, replicas=replicas, semente=semente)[0].assign(**{coluna: valor})
        for valor, sub in df.groupby(coluna, sort=True)
    ]
    res = pd.concat(partes, ignore_index=True)
    return res[[coluna] + [c for c in res.columns if c != coluna]]


def bootstrap_consistencia(df: pd.DataFrame, *, replicas: int = REPLICAS_BOOTSTRAP,
                           semente: int = SEMENTE_BOOTSTRAP) -> pd.DataFrame:
    """IC de 95% (percentil) de ASR, ADR, entropia média e entropia média entre as
    questões instáveis, uma linha por (modelo, métrica). É o bootstrap da acurácia
    (ADR-010): com a mesma semente, sorteia as mesmas questões em cada réplica.

    Em ``entropia_media_instaveis``, ``n_questoes`` é o número de questões
    instáveis do modelo, e a réplica que não sorteou nenhuma delas fica fora do
    percentil. Levanta ValueError se a coleta não estiver completa."""
    por_q = dispersao_por_questao(df).merge(
        df[["questao_id", "area"]].drop_duplicates(), on="questao_id")
    indice = ["area", "questao_id"]
    n_exec = por_q.pivot(index=indice, columns="modelo", values="n_exec")
    incompletos = int((n_exec != N_EXECUCOES).to_numpy().sum())
    if incompletos:
        raise ValueError(
            f"{incompletos} par(es) (questão, modelo) sem exatamente {N_EXECUCOES} "
            "execuções; a inferência exige a coleta completa para todos os modelos")
    entropia = por_q.pivot(index=indice, columns="modelo", values="entropia").sort_index()
    instavel = entropia > 0
    n = len(entropia)
    n_inst = instavel.sum()
    modelos = sorted(entropia.columns, key=lambda m: (n_inst[m], m))

    rng = np.random.default_rng(semente)
    soma_h = np.zeros((replicas, len(modelos)))
    soma_inst = np.zeros((replicas, len(modelos)))
    for _, bloco in entropia[modelos].groupby(level="area", sort=True):
        tam = len(bloco)
        vezes = rng.multinomial(tam, np.full(tam, 1.0 / tam), size=replicas)
        h = bloco.to_numpy()
        soma_h += np.dot(vezes, h)
        soma_inst += np.dot(vezes, (h > 0).astype(float))
    with np.errstate(divide="ignore", invalid="ignore"):
        reps = {
            "asr": 1.0 - soma_inst / n,
            "adr": soma_inst / n,
            "entropia_media": soma_h / n,
            "entropia_media_instaveis": soma_h / soma_inst,
        }
    total_h = entropia[modelos].sum()
    linhas = []
    for i, m in enumerate(modelos):
        k = int(n_inst[m])
        pontual = {
            "asr": 1.0 - k / n, "adr": k / n, "entropia_media": total_h[m] / n,
            "entropia_media_instaveis": total_h[m] / k if k else float("nan"),
        }
        for metrica, amostra in reps.items():
            so_instaveis = metrica == "entropia_media_instaveis"
            validas = amostra[:, i][~np.isnan(amostra[:, i])]
            inf, sup = (np.percentile(validas, [2.5, 97.5]) if len(validas)
                        else (float("nan"), float("nan")))
            linhas.append({
                "modelo": m, "metrica": metrica,
                "n_questoes": k if so_instaveis else n,
                "valor": float(pontual[metrica]),
                "ic95_inf": float(inf), "ic95_sup": float(sup),
            })
    return pd.DataFrame(linhas)


def bootstrap_consistencia_por_grupo(df: pd.DataFrame, coluna: str, *,
                                     replicas: int = REPLICAS_BOOTSTRAP,
                                     semente: int = SEMENTE_BOOTSTRAP) -> pd.DataFrame:
    """``bootstrap_consistencia`` dentro de cada valor de ``coluna`` (``area`` ou
    ``ano``). Descritivo, como os intervalos da acurácia por recorte."""
    partes = [
        bootstrap_consistencia(sub, replicas=replicas, semente=semente).assign(**{coluna: valor})
        for valor, sub in df.groupby(coluna, sort=True)
    ]
    res = pd.concat(partes, ignore_index=True)
    return res[[coluna] + [c for c in res.columns if c != coluna]]


def acerto_maioria(df: pd.DataFrame) -> pd.DataFrame:
    """Matriz (area, questao_id) × modelo binarizada pelo voto da maioria."""
    return acertos_por_questao(df) >= MIN_ACERTOS_MAIORIA


def questoes_por_modelos_que_erram(df: pd.DataFrame) -> pd.DataFrame:
    """Nº de questões por quantidade de modelos que as erram pelo voto da maioria."""
    erram = (~acerto_maioria(df)).sum(axis=1)
    n_modelos = df["modelo"].nunique()
    cont = erram.value_counts().reindex(range(n_modelos + 1), fill_value=0)
    return cont.rename_axis("modelos_erram").reset_index(name="n_questoes")


def questoes_dificeis(df: pd.DataFrame, *, min_modelos: Optional[int] = None) -> pd.DataFrame:
    """Questões que ao menos ``min_modelos`` modelos erram pelo voto da maioria
    (padrão: mais da metade dos modelos), da mais errada para a menos.
    ``acertos_execucoes`` soma as execuções certas de todos os modelos."""
    acertos = acertos_por_questao(df)
    if min_modelos is None:
        min_modelos = acertos.shape[1] // 2 + 1
    res = pd.DataFrame({
        "acertos_execucoes": acertos.sum(axis=1),
        "modelos_erram": (acertos < MIN_ACERTOS_MAIORIA).sum(axis=1),
    }).reset_index()
    res = res.merge(df.drop_duplicates("questao_id")[["questao_id", "ano", "numero"]],
                    on="questao_id")
    res = res[res["modelos_erram"] >= min_modelos]
    res = res.sort_values(["acertos_execucoes", "ano", "area", "numero"])
    return res[["ano", "area", "numero", "questao_id",
                "acertos_execucoes", "modelos_erram"]].reset_index(drop=True)


def cochran_q(df: pd.DataFrame) -> pd.DataFrame:
    """Q de Cochran sobre a acurácia binarizada (voto da maioria): H0 de que todos
    os modelos têm a mesma proporção de acertos. Uma linha, com gl = modelos − 1."""
    from statsmodels.stats.contingency_tables import cochrans_q

    binaria = acerto_maioria(df)
    r = cochrans_q(binaria.to_numpy().astype(int), return_object=True)
    return pd.DataFrame([{
        "n_questoes": len(binaria), "n_modelos": binaria.shape[1],
        "q": float(r.statistic), "gl": int(r.df), "p_valor": float(r.pvalue),
    }])


def mcnemar_holm(df: pd.DataFrame, *, alfa: float = ALFA) -> pd.DataFrame:
    """McNemar exato (binomial) para cada par de modelos, sobre a acurácia
    binarizada (voto da maioria), com p-valores ajustados por Holm na família de
    todos os pares. ``so_a``/``so_b`` são os pares discordantes: questões que só
    aquele modelo acertou."""
    from statsmodels.stats.contingency_tables import mcnemar
    from statsmodels.stats.multitest import multipletests

    acertos = acertos_por_questao(df)
    binaria = acertos >= MIN_ACERTOS_MAIORIA
    # Mesma ordem do bootstrap, para o par (a, b) ser o mesmo nas duas tabelas.
    modelos = _ordem_por_acuracia(acertos)
    linhas = []
    for a, b in combinations(modelos, 2):
        xa, xb = binaria[a].to_numpy(), binaria[b].to_numpy()
        tabela = [[int((xa & xb).sum()), int((xa & ~xb).sum())],
                  [int((~xa & xb).sum()), int((~xa & ~xb).sum())]]
        linhas.append({
            "modelo_a": a, "modelo_b": b,
            "acuracia_maioria_a": float(xa.mean()), "acuracia_maioria_b": float(xb.mean()),
            "so_a": tabela[0][1], "so_b": tabela[1][0],
            "p_valor": float(mcnemar(tabela, exact=True).pvalue),
        })
    res = pd.DataFrame(linhas, columns=["modelo_a", "modelo_b", "acuracia_maioria_a",
                                        "acuracia_maioria_b", "so_a", "so_b", "p_valor"])
    if res.empty:
        return res.assign(p_holm=[], significativo=[])
    rejeita, p_holm, _, _ = multipletests(res["p_valor"], alpha=alfa, method="holm")
    return res.assign(p_holm=p_holm, significativo=rejeita)


# --- Saída -------------------------------------------------------------------


def _fmt_float(v: float) -> str:
    # p-valores muito pequenos sumiriam como 0.000 com três casas.
    return f"{v:.3f}" if v == 0 or abs(v) >= 0.001 else f"{v:.2e}"


def emitir(secoes: dict[str, pd.DataFrame], formato: str) -> None:
    """``tabela`` → terminal (humano); ``csv``/``json`` → stdout (máquina/TCC)."""
    if formato == "json":
        print(json.dumps({k: v.to_dict(orient="records") for k, v in secoes.items()},
                         ensure_ascii=False, indent=2))
        return
    if formato == "csv":
        for nome, df in secoes.items():
            print(f"# {nome}")
            print(df.to_csv(index=False), end="")
        return
    for nome, df in secoes.items():  # tabela
        LOG.info("\n== %s ==", nome)
        LOG.info(df.to_string(index=False, float_format=_fmt_float))


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Calcula acurácia (geral/área), ASR, entropia das respostas e, com "
                    "--inferencia, os intervalos e testes das ADR-010 e ADR-011 (etapa 5).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=enem_benchmark"),
                   help="conninfo/URL do Postgres (ou env DATABASE_URL)")
    p.add_argument("--modelo", nargs="+", metavar="NOME|ID", default=None,
                   help="restringe a estes modelos (nome ou código; default: os principais)")
    p.add_argument("--only", type=int, nargs="+", metavar="ANO", default=None,
                   help="restringe a estes anos")
    p.add_argument("--area", choices=["LC", "CH", "CN", "MT"], default=None,
                   help="restringe a uma área")
    p.add_argument("--fase", choices=["inicial", "reavaliacao"], default="inicial",
                   help="fase do desenho experimental")
    p.add_argument("--formato", choices=["tabela", "csv", "json"], default="tabela",
                   help="tabela (terminal) ou csv/json (stdout, p/ máquina)")
    p.add_argument("--dificeis", action="store_true",
                   help="lista as questões que a maioria dos modelos erra (exige coleta completa)")
    p.add_argument("--inferencia", action="store_true",
                   help="acrescenta bootstrap (acurácia e consistência), Q de Cochran e "
                        "McNemar/Holm (ADR-010 e ADR-011)")
    return p.parse_args(argv)


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    with psycopg.connect(args.dsn) as conn:
        with conn.cursor() as cur:
            if cur.execute("SELECT to_regclass('public.resposta')").fetchone()[0] is None:
                LOG.error("schema não aplicado — rode carregar_bd.py --recriar-schema")
                return 2
            try:
                modelo_ids = resolver_modelos(cur, args.modelo)
            except ValueError as e:
                LOG.error("%s", e)
                return 2
            df = extrair_respostas(cur, fase=args.fase, anos=args.only,
                                   area=args.area, modelo_ids=modelo_ids)

    if df.empty:
        LOG.error("nenhuma resposta encontrada (fase=%s only=%s area=%s modelo=%s)",
                  args.fase, args.only, args.area, args.modelo)
        return 2

    LOG.info("base: %d execuções | %d questões | %d modelos",
             len(df), df["questao_id"].nunique(), df["modelo"].nunique())
    secoes = {
        "acuracia_geral": acuracia_geral(df),
        "acuracia_por_area": acuracia_por_area(df),
        "answer_stability_rate": answer_stability_rate(df),
        "entropia_respostas": entropia_respostas(df),
        "padroes_resposta": padroes_resposta(df),
    }
    if args.dificeis:
        try:
            secoes.update({
                "questoes_por_modelos_que_erram": questoes_por_modelos_que_erram(df),
                "questoes_dificeis": questoes_dificeis(df),
            })
        except ValueError as e:
            LOG.error("%s", e)
            return 2
    if args.inferencia:
        if args.only or args.area or args.modelo:
            LOG.warning("aviso: com --only/--area/--modelo a inferência sai da família "
                        "dos 21 pares da ADR-010; trate o resultado como exploratório")
        try:
            por_modelo, por_par = bootstrap_acuracia(df)
            secoes.update({
                "bootstrap_acuracia": por_modelo,
                "bootstrap_diferenca_pares": por_par,
                "bootstrap_acuracia_por_area": bootstrap_acuracia_por_grupo(df, "area"),
                "bootstrap_acuracia_por_ano": bootstrap_acuracia_por_grupo(df, "ano"),
                "cochran_q": cochran_q(df),
                "mcnemar_holm": mcnemar_holm(df),
                "bootstrap_consistencia": bootstrap_consistencia(df),
                "bootstrap_consistencia_por_area": bootstrap_consistencia_por_grupo(df, "area"),
                "bootstrap_consistencia_por_ano": bootstrap_consistencia_por_grupo(df, "ano"),
            })
        except ValueError as e:
            LOG.error("%s", e)
            return 2
    emitir(secoes, args.formato)
    return 0


if __name__ == "__main__":
    sys.exit(main())
