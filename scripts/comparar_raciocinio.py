#!/usr/bin/env python3
"""
Compara o Claude Haiku 4.5 com e sem raciocínio ligado nas 1.766 questões.

A condição com raciocínio tem 3 execuções por questão; da condição sem
raciocínio entram as 3 primeiras das 5. Com 3 execuções, a maioria é 2 de 3.
Usa as funções do estatisticas.py (mesmo bootstrap estratificado por área, mesma
semente, McNemar exato), com o número de execuções trocado para 3. É uma única
comparação, então não há correção de Holm.

Uso:
    python scripts/comparar_raciocinio.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd
import psycopg
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).resolve().parent))

import estatisticas as est  # noqa: E402

SEM = "claude-haiku-4-5-20251001"
COM = "claude-haiku-4-5-20251001-raciocinio"
N_EXECUCOES = 3

SQL_CUSTO = """
SELECT m.codigo,
       count(*)                                              AS execucoes,
       avg(r.tokens_saida)                                   AS saida_media,
       avg(r.tokens_entrada)                                 AS entrada_media,
       sum(r.tokens_entrada * m.custo_entrada_por_milhao
           + r.tokens_saida * m.custo_saida_por_milhao) / 1e6 AS custo_usd,
       percentile_cont(0.5) WITHIN GROUP (
           ORDER BY extract(epoch FROM e.finalizada_em - e.iniciada_em)) AS segundos_mediana,
       avg((r.num_reapresentacoes > 0)::int)                 AS taxa_reprompt,
       avg((r.letra_escolhida IS NULL)::int)                 AS taxa_sem_letra
FROM   execucao e
JOIN   resposta r ON r.execucao_id = e.id
JOIN   modelo m   ON m.id = e.modelo_id
JOIN   vw_questao vq ON vq.questao_id = e.questao_id AND vq.incluida_corpus
WHERE  m.codigo = ANY(%s) AND e.fase = 'inicial' AND e.numero_execucao <= %s
GROUP  BY 1
"""


def main() -> int:
    est.N_EXECUCOES = N_EXECUCOES
    est.MIN_ACERTOS_MAIORIA = N_EXECUCOES // 2 + 1
    pd.set_option("display.width", 160)
    dsn = os.environ.get("DATABASE_URL", "dbname=enem_benchmark")
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        ids = est.resolver_modelos(cur, [SEM, COM])
        df = est.extrair_respostas(cur, fase="inicial", modelo_ids=ids)
        cur.execute(SQL_CUSTO, ([SEM, COM], N_EXECUCOES))
        custo = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    df = df[df["numero_execucao"] <= N_EXECUCOES]

    print("\n== Execuções por condição ==")
    print(df.groupby("modelo").size().to_string())

    por_modelo, por_par = est.bootstrap_acuracia(df)
    print("\n== Acurácia média (IC 95%, bootstrap) ==")
    print(por_modelo.to_string(index=False))
    print("\n== Diferença (A − B) ==")
    print(por_par.to_string(index=False))

    print("\n== McNemar exato sobre a maioria (2 de 3), sem Holm ==")
    print(est.mcnemar_holm(df).drop(columns=["p_holm", "significativo"]).to_string(index=False))

    print("\n== Acurácia por área (IC 95%) ==")
    print(est.bootstrap_acuracia_por_grupo(df, "area").to_string(index=False))

    print("\n== Diferença por área (A − B, IC 95%) ==")
    for area, sub in df.groupby("area", sort=True):
        par = est.bootstrap_acuracia(sub)[1].iloc[0]
        print(f"{area}: {par['modelo_a']} − {par['modelo_b']} = "
              f"{100 * par['diferenca_media_execucoes']:.2f} pp "
              f"({100 * par['ic95_inf']:.2f} a {100 * par['ic95_sup']:.2f})")

    print("\n== McNemar por área (maioria, sem Holm) ==")
    for area, sub in df.groupby("area", sort=True):
        r = est.mcnemar_holm(sub).iloc[0]
        print(f"{area}: só {r['modelo_a']} {r['so_a']} | só {r['modelo_b']} {r['so_b']} | "
              f"p = {r['p_valor']:.4f}")

    print("\n== Consistência nas 3 execuções ==")
    asr = est.answer_stability_rate(df)
    print(asr.to_string(index=False))
    print(est.padroes_resposta(df).to_string(index=False))
    cons = est.bootstrap_consistencia(df)
    print(cons[cons["metrica"] == "asr"].to_string(index=False))

    print("\n== Custo, tokens e tempo ==")
    print(custo.to_string(index=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
