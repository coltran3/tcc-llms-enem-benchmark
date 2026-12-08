#!/usr/bin/env python3
"""
Tabelas da categorização de erros a partir dos 200 rótulos finais do pesquisador.

A concordância com a LLM auxiliar usa o rótulo às cegas (categoria_cega, quando a
adjudicação o trocou); as frequências usam o rótulo final.

A amostra tem 25 erros sorteados por modelo, mas os modelos erram em quantidades
diferentes. A distribuição geral e a por área estimam a de todos os erros dos 7
modelos principais: cada item pesa N_modelo / 25, e o IC vem de um bootstrap que
reamostra dentro de cada modelo. Por modelo, a amostra é aleatória simples e o
IC é o de Wilson. No cruzamento modelo × área, célula com menos de 20 erros
junta lógica e semântica em "não factual".

Uso:
    python scripts/tabelas_categorizacao.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import psycopg
from dotenv import load_dotenv
from statsmodels.stats.proportion import proportion_confint

load_dotenv()
sys.path.insert(0, str(Path(__file__).resolve().parent))

from classificar_erros import kappa_cohen  # noqa: E402

CATEGORIAS = ["semantica", "logica", "factual"]
AREAS = ["LC", "CH", "CN", "MT"]
MIN_CELULA = 20
N_BOOT = 10000
SEMENTE = 0
AUXILIAR = "Claude Sonnet 5.5"

SQL_AMOSTRA = """
SELECT e.id AS execucao_id, m.nome AS modelo, m.principal, vq.area_codigo AS area,
       p.categoria::text AS categoria,
       coalesce(p.categoria_cega, p.categoria)::text AS cega, l.categoria::text AS auxiliar
FROM   amostra_concordancia a
JOIN   execucao e ON e.id = a.execucao_id
JOIN   modelo m   ON m.id = e.modelo_id
JOIN   vw_questao vq ON vq.questao_id = e.questao_id
JOIN   classificacao_erro p ON p.execucao_id = e.id AND p.classificado_por = 'pesquisador'
JOIN   classificacao_erro l ON l.execucao_id = e.id
JOIN   modelo_auxiliar x ON x.id = l.modelo_auxiliar_id AND x.nome = %s
"""

# População = erros com cadeia, que são os que o auxiliar classificou.
SQL_POPULACAO = """
SELECT m.nome AS modelo, vq.area_codigo AS area, l.categoria::text AS categoria
FROM   classificacao_erro l
JOIN   modelo_auxiliar x ON x.id = l.modelo_auxiliar_id
JOIN   execucao e ON e.id = l.execucao_id
JOIN   modelo m   ON m.id = e.modelo_id
JOIN   vw_questao vq ON vq.questao_id = e.questao_id
WHERE  x.nome = %s
"""


def proporcoes_ponderadas(df: pd.DataFrame, chave: str | None) -> pd.DataFrame:
    grupos = df.groupby(chave) if chave else [("geral", df)]
    linhas = {}
    for nome, g in grupos:
        total = g["peso"].sum()
        linhas[nome] = {c: g.loc[g["categoria"] == c, "peso"].sum() / total for c in CATEGORIAS}
    return pd.DataFrame(linhas).T


def bootstrap(df: pd.DataFrame, chave: str | None) -> tuple[np.ndarray, np.ndarray]:
    rng = np.random.default_rng(SEMENTE)
    por_modelo = [g for _, g in df.groupby("modelo")]
    base = proporcoes_ponderadas(df, chave)
    reps = np.empty((N_BOOT, *base.shape))
    for b in range(N_BOOT):
        amostra = pd.concat(g.iloc[rng.integers(0, len(g), len(g))] for g in por_modelo)
        reps[b] = proporcoes_ponderadas(amostra, chave).reindex(base.index).fillna(0).to_numpy()
    return np.percentile(reps, 2.5, axis=0), np.percentile(reps, 97.5, axis=0)


def tabela_ponderada(df: pd.DataFrame, chave: str | None, titulo: str) -> None:
    base = proporcoes_ponderadas(df, chave)
    lo, hi = bootstrap(df, chave)
    n = df.groupby(chave).size() if chave else pd.Series({"geral": len(df)})
    linhas = []
    for i, nome in enumerate(base.index):
        linha = {"grupo": nome, "n_amostra": int(n[nome])}
        for j, c in enumerate(CATEGORIAS):
            linha[c] = f"{100 * base.iloc[i, j]:.1f} ({100 * lo[i, j]:.1f}–{100 * hi[i, j]:.1f})"
        linhas.append(linha)
    print(f"\n== {titulo} ==")
    print(pd.DataFrame(linhas).to_string(index=False))


def concordancia(amostra: pd.DataFrame) -> None:
    a, b = amostra["cega"].to_numpy(), amostra["auxiliar"].to_numpy()
    k = kappa_cohen(list(a), list(b))
    rng = np.random.default_rng(SEMENTE)
    reps = []
    for _ in range(N_BOOT):
        i = rng.integers(0, len(a), len(a))
        reps.append(kappa_cohen(list(a[i]), list(b[i])))
    lo, hi = np.percentile(reps, [2.5, 97.5])
    print(f"== Concordância com o {AUXILIAR} (rótulo às cegas, n = {len(a)}) ==")
    print(f"acordo {100 * (a == b).mean():.1f}% ({(a == b).sum()}/{len(a)}) | "
          f"kappa {k:.3f} (IC 95% {lo:.3f}–{hi:.3f})")
    print(pd.crosstab(amostra["cega"], amostra["auxiliar"], rownames=["pesquisador"],
                      colnames=[AUXILIAR], margins=True).to_string())
    trocados = amostra[amostra["cega"] != amostra["categoria"]]
    print(f"adjudicados: {len(trocados)}",
          trocados.groupby(["cega", "categoria"]).size().to_dict())


def main() -> int:
    pd.set_option("display.width", 200)
    dsn = os.environ.get("DATABASE_URL", "dbname=enem_benchmark")
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute(SQL_AMOSTRA, (AUXILIAR,))
        amostra = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
        cur.execute(SQL_POPULACAO, (AUXILIAR,))
        pop = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])

    n_pop = pop.groupby("modelo").size()
    n_amostra = amostra.groupby("modelo").size()
    amostra["peso"] = amostra["modelo"].map(n_pop / n_amostra)
    principais = amostra[amostra["principal"]]

    concordancia(amostra)

    print("\n== Amostra ==")
    print(f"{len(amostra)} rótulos; {len(principais)} dos 7 modelos principais.")
    print("Categorias na amostra:", amostra["categoria"].value_counts().to_dict())
    print("Composição por área na amostra:")
    print(pd.crosstab(amostra["modelo"], amostra["area"]).reindex(columns=AREAS).to_string())
    print("Erros com cadeia por modelo (peso = N / 25):")
    print(pd.DataFrame({"N": n_pop, "amostra": n_amostra,
                        "peso": (n_pop / n_amostra).round(2)}).to_string())

    tabela_ponderada(principais, None,
                     f"Geral, 7 modelos principais, estimativa para {n_pop[principais['modelo'].unique()].sum()} "
                     "erros (%, IC 95% bootstrap)")
    tabela_ponderada(principais, "area", "Por área, 7 modelos principais (%, IC 95% bootstrap)")

    print("\n== Por modelo (n = 25 cada; %, IC 95% de Wilson) ==")
    linhas = []
    for modelo, g in amostra.groupby("modelo"):
        linha = {"modelo": modelo, "n": len(g)}
        for c in CATEGORIAS:
            k = int((g["categoria"] == c).sum())
            lo, hi = proportion_confint(k, len(g), method="wilson")
            linha[c] = f"{k:2d} = {100 * k / len(g):4.0f} ({100 * lo:.0f}–{100 * hi:.0f})"
        linhas.append(linha)
    print(pd.DataFrame(linhas).to_string(index=False))

    print(f"\n== Modelo × área (contagens; célula < {MIN_CELULA} → factual / não factual) ==")
    linhas = []
    for (modelo, area), g in amostra.groupby(["modelo", "area"]):
        cont = g["categoria"].value_counts()
        if len(g) < MIN_CELULA:
            texto = f"F {cont.get('factual', 0)} / NF {len(g) - cont.get('factual', 0)}"
        else:
            texto = " / ".join(f"{c[:3]} {cont.get(c, 0)}" for c in CATEGORIAS)
        linhas.append({"modelo": modelo, "area": area, "celula": texto})
    cruz = pd.DataFrame(linhas).pivot(index="modelo", columns="area", values="celula")
    print(cruz.reindex(columns=AREAS).fillna("—").to_string())

    print(f"\n== Complementar: distribuição do {AUXILIAR} em todos os erros com cadeia ==")
    pop_princ = pop[pop["modelo"].isin(principais["modelo"].unique())]
    dist = pop_princ["categoria"].value_counts()
    print(f"7 principais, N = {len(pop_princ)}:",
          {c: f"{dist.get(c, 0)} ({100 * dist.get(c, 0) / len(pop_princ):.1f}%)"
           for c in [*CATEGORIAS, "nao_classificavel"]})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
