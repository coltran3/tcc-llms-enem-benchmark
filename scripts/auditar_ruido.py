#!/usr/bin/env python3
"""Audita as linhas descartadas por conteúdo dentro de questões e textos-base.

Registra cada linha que ``parse_provas.segmentar`` descarta (cabeçalho, rodapé,
marca d'água, número de linha do texto-base, "Questões de X a Y" no corpo) com a
regra que a descartou, via o callback ``ao_descartar``. Não altera o parse.

Saída: um CSV com um descarte por linha + resumo por regra no terminal. Os
parâmetros da execução (língua, anos) e a proveniência (arquivo e sha256 da
prova) vão em cada linha do CSV, para a auditoria ser reproduzível.

Uso:
    python scripts/auditar_ruido.py descartes.csv
    python scripts/auditar_ruido.py descartes.csv --only 2016 --lingua espanhol
"""
from __future__ import annotations

import argparse
import csv
import logging
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

# Diretório dos scripts no sys.path: o irmão parse_provas importa de qualquer cwd ou via -m.
sys.path.insert(0, str(Path(__file__).resolve().parent))

import parse_provas as pp  # noqa: E402

LOG = logging.getLogger("auditar_ruido")

CAMPOS = [
    "ano", "aplicacao", "dia", "prova", "prova_sha256", "lingua_corpus",
    "area", "numero", "lingua", "texto_base", "incluida",
    "pagina", "y0", "x0", "fora_bandas", "regra", "texto",
]


def auditar_grupo(g: pp.Grupo, raw: Path, lingua_corpus: str, rev_gab: dict) -> list:
    """Processa um dia e devolve um dict por linha descartada."""
    descartes: list = []

    def ao_descartar(ln, motivo, questao, texto_base):
        descartes.append((ln, motivo, questao, texto_base))

    pp.processar_grupo(g, raw, lingua_corpus, rev_gab, ao_descartar)

    # lido depois do processamento: incluida_corpus só é decidido no fim do grupo
    linhas = []
    for ln, motivo, q, base in descartes:
        linhas.append({
            "ano": g.ano, "aplicacao": g.aplicacao, "dia": g.dia,
            "prova": g.prova["arquivo"], "prova_sha256": g.prova.get("sha256", ""),
            "lingua_corpus": lingua_corpus,
            "area": q.area_codigo if q else "", "numero": q.numero if q else "",
            "lingua": (q.lingua or "") if q else "",
            "texto_base": f"{base[0]}-{base[1]}" if base else "",
            "incluida": q.incluida_corpus if q else "",
            "pagina": ln.pagina, "y0": round(ln.y0, 1), "x0": round(ln.x0, 1),
            "fora_bandas": not (pp.BANDA_TOPO <= ln.y0 <= pp.BANDA_RODAPE),
            "regra": motivo, "texto": ln.texto.strip(),
        })
    return linhas


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(
        description="Audita as linhas descartadas como ruído pelo parse_provas.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("saida", type=Path, help="CSV de saída")
    p.add_argument("--raw", type=Path, default=raiz / "data" / "raw",
                   help="diretório com os PDFs e o manifest.json")
    p.add_argument("--revisoes-gabarito", type=Path, default=pp.REVISOES_GABARITO,
                   help="revisões de gabarito de fonte oficial fora do PDF")
    p.add_argument("--lingua", choices=list(pp.LINGUAS), default="ingles",
                   help="língua mantida no corpus nos itens de Língua Estrangeira")
    p.add_argument("--only", type=int, nargs="+", metavar="ANO", default=None,
                   help="audita apenas estes anos")
    return p.parse_args(argv)


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    grupos = pp.agrupar_por_dia(pp.carregar_manifesto(args.raw / "manifest.json"))
    if args.only:
        grupos = [g for g in grupos if g.ano in set(args.only)]
    rev_gab = pp.carregar_revisoes_gabarito(args.revisoes_gabarito)

    linhas: list = []
    falhas: list = []
    for g in grupos:
        if not g.prova:
            LOG.warning("%s/d%s: sem prova no manifesto — pulando", g.ano, g.dia)
            continue
        try:
            linhas.extend(auditar_grupo(g, args.raw, args.lingua, rev_gab))
        except Exception as exc:  # noqa: BLE001
            falhas.append(f"{g.ano}/d{g.dia}: {exc}")
            LOG.error("ERRO %s/d%s: %s", g.ano, g.dia, exc)

    linhas.sort(key=lambda d: (d["ano"], d["aplicacao"], d["dia"], d["area"],
                               str(d["numero"]).zfill(3), d["pagina"], d["y0"], d["x0"]))
    args.saida.parent.mkdir(parents=True, exist_ok=True)
    with args.saida.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CAMPOS)
        w.writeheader()
        w.writerows(linhas)

    LOG.info("total descartes: %d (língua %s, anos %s) -> %s", len(linhas), args.lingua,
             " ".join(map(str, args.only)) if args.only else "todos", args.saida)
    LOG.info("por regra x fora_bandas:")
    for k, v in sorted(Counter((d["regra"], d["fora_bandas"]) for d in linhas).items()):
        LOG.info("   %s %d", k, v)
    for f in falhas:
        LOG.info("  falha: %s", f)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
