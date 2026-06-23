#!/usr/bin/env python3
"""
Etapa 5 da POC: calcula as estatísticas iniciais sobre as respostas (ADR-007).

Lê uma única vez do Postgres (``vw_resposta_avaliada`` ⋈ ``vw_questao``) um
*long frame* — uma linha por execução — e calcula em pandas:
  * acurácia geral (por modelo);
  * acurácia por área (modelo × LC/CH/CN/MT);
  * answer stability rate (ASR) — definição de Onan2026.

O SQL é só a fronteira de extração; toda agregação é em pandas. O script apenas lê
o banco (não escreve).

Uso:
    python scripts/estatisticas.py                       # tabelas no terminal
    python scripts/estatisticas.py --area MT --only 2025 # filtra área/ano
    python scripts/estatisticas.py --modelo "GPT-4o mini"
    python scripts/estatisticas.py --formato csv  > stats.csv   # saída p/ máquina
    python scripts/estatisticas.py --formato json > stats.json
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from typing import Optional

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
    """Resolve filtros de modelo (nome ou identificador_api, case-insensitive) para
    ids. Devolve None se não há filtro (= todos). Levanta ValueError se algum não casar."""
    if not filtros:
        return None
    cur.execute("SELECT id, nome, identificador_api FROM modelo ORDER BY nome")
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


def answer_stability_rate(df: pd.DataFrame) -> pd.DataFrame:
    """ASR (Onan2026): fração de questões em que TODAS as execuções deram a mesma
    alternativa. ADR (drift) = 1 − ASR. NULL (não respondeu) é categoria própria.

    ⚠ Difere de Onan2026: aqui as execuções repetidas saem de UMA sessão (5/questão),
    não de 3 runs espalhados numa semana — capturamos variância de amostragem, não
    *temporal consistency*. Limitação assumida da POC (TCC 1); adiada ao TCC final.
    Ver docs/architecture.md (ADR-007)."""
    por_q = df.groupby(["modelo", "questao_id"]).agg(
        n_exec=("letra_escolhida", "size"),
        n_letras=("letra_escolhida", lambda s: s.fillna("-").nunique()),
    ).reset_index()  # modelo/questao_id voltam a ser colunas p/ o groupby seguinte
    por_q = por_q[por_q["n_exec"] >= 2]  # 1 só execução não tem o que ser "estável"
    por_q = por_q.assign(estavel=por_q["n_letras"].eq(1))
    asr = por_q.groupby("modelo", as_index=False).agg(
        n_questoes=("estavel", "size"),
        asr=("estavel", "mean"),
    )
    asr["adr"] = 1.0 - asr["asr"]
    return asr.sort_values("asr", ascending=False, ignore_index=True)


# --- Saída -------------------------------------------------------------------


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
        LOG.info(df.to_string(index=False, float_format=lambda v: f"{v:.3f}"))


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Calcula acurácia (geral/área) e answer stability rate (etapa 5).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=enem_benchmark"),
                   help="conninfo/URL do Postgres (ou env DATABASE_URL)")
    p.add_argument("--modelo", nargs="+", metavar="NOME|ID", default=None,
                   help="restringe a estes modelos (nome ou identificador_api)")
    p.add_argument("--only", type=int, nargs="+", metavar="ANO", default=None,
                   help="restringe a estes anos")
    p.add_argument("--area", choices=["LC", "CH", "CN", "MT"], default=None,
                   help="restringe a uma área")
    p.add_argument("--fase", choices=["inicial", "reavaliacao"], default="inicial",
                   help="fase do desenho experimental")
    p.add_argument("--formato", choices=["tabela", "csv", "json"], default="tabela",
                   help="tabela (terminal) ou csv/json (stdout, p/ máquina)")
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
    emitir({
        "acuracia_geral": acuracia_geral(df),
        "acuracia_por_area": acuracia_por_area(df),
        "answer_stability_rate": answer_stability_rate(df),
    }, args.formato)
    return 0


if __name__ == "__main__":
    sys.exit(main())
