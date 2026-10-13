#!/usr/bin/env python3
"""
Etapa 3 da POC: persiste no Postgres as questões parseadas em memória por
``parse_provas`` (não há JSON intermediário em disco).

O BD é uma FUNÇÃO PURA de (PDFs pinados por sha256, código do parser,
revisoes.json). A carga é IDEMPOTENTE e terminal: rodar N vezes converge no
mesmo estado. Precedência por questão e reprodutibilidade em docs/architecture.md
(ADR-004); resumo:
  1. tem revisão em revisoes.json -> grava o revisado (vence) e carimba revisado_em;
  2. sem revisão e não flagueada  -> grava o parser, mas nunca sobre linha revisada;
  3. sem revisão e flagueada      -> entra PENDENTE (fora do benchmark até revisar).

Uso:
    python scripts/carregar_bd.py                      # carga incremental
    python scripts/carregar_bd.py --recriar-schema     # rebuild do zero (pede confirmação)
    python scripts/carregar_bd.py --recriar-schema --sim  # idem, sem perguntar (CI)
    python scripts/carregar_bd.py --only 2025
    DATABASE_URL=postgresql://... python scripts/carregar_bd.py
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

import psycopg

# Diretório dos scripts no sys.path: o irmão parse_provas importa de qualquer cwd ou via -m.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from parse_provas import LETRAS, gerar_saidas  # noqa: E402

LOG = logging.getLogger("carregar_bd")


# --- Revisões ----------------------------------------------------------------


def carregar_revisoes(caminho: Path) -> dict:
    """Indexa as revisões manuais por (ano, aplicacao, area, numero, lingua)."""
    if not caminho.exists():
        LOG.warning("arquivo de revisões não encontrado (%s) — nenhuma aplicada", caminho)
        return {}
    with caminho.open(encoding="utf-8") as fh:
        dados = json.load(fh)
    idx: dict = {}
    for r in dados.get("revisoes", []):
        chave = (r["ano"], r.get("aplicacao", "regular"), r["area"], r["numero"], r.get("lingua"))
        if "revisado_em" not in r:
            raise ValueError(f"revisão {chave} sem 'revisado_em' (obrigatório p/ travar a linha)")
        if chave in idx:
            LOG.warning("revisão duplicada para %s — usando a última do arquivo", chave)
        idx[chave] = r
    return idx


# --- Upserts (idempotentes) --------------------------------------------------


def _areas(cur) -> dict:
    cur.execute("SELECT codigo, id FROM area")
    return {codigo: id for codigo, id in cur.fetchall()}


def _upsert_edicao(cur, ano: int, aplicacao: str) -> int:
    cur.execute(
        """INSERT INTO edicao (ano, aplicacao) VALUES (%s, %s)
           ON CONFLICT (ano, aplicacao) DO UPDATE SET aplicacao = EXCLUDED.aplicacao
           RETURNING id""",
        (ano, aplicacao),
    )
    return cur.fetchone()[0]


def _upsert_prova(cur, edicao_id: int, area_id: int, caderno_cor, fonte: dict) -> int:
    cur.execute(
        """INSERT INTO prova (edicao_id, area_id, caderno_cor,
                              prova_arquivo, prova_sha256, gabarito_arquivo, gabarito_sha256)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT (edicao_id, area_id) DO UPDATE SET
               caderno_cor      = EXCLUDED.caderno_cor,
               prova_arquivo    = EXCLUDED.prova_arquivo,
               prova_sha256     = EXCLUDED.prova_sha256,
               gabarito_arquivo = EXCLUDED.gabarito_arquivo,
               gabarito_sha256  = EXCLUDED.gabarito_sha256
           RETURNING id""",
        (edicao_id, area_id, caderno_cor,
         fonte.get("prova"), fonte.get("prova_sha256"),
         fonte.get("gabarito"), fonte.get("gabarito_sha256")),
    )
    return cur.fetchone()[0]


_SQL_QUESTAO = """
    INSERT INTO questao (prova_id, numero, lingua, enunciado, anulada,
                         incluida_corpus, motivo_exclusao, depende_descricao,
                         revisar_manual, motivo_revisao, revisado_em, revisado_por)
    VALUES (%(prova_id)s, %(numero)s, %(lingua)s, %(enunciado)s, %(anulada)s,
            %(incluida_corpus)s, %(motivo_exclusao)s, %(depende_descricao)s,
            %(revisar_manual)s, %(motivo_revisao)s, %(revisado_em)s, %(revisado_por)s)
    ON CONFLICT (prova_id, numero, COALESCE(lingua, '')) DO UPDATE SET
        enunciado       = EXCLUDED.enunciado,
        anulada         = EXCLUDED.anulada,
        incluida_corpus = EXCLUDED.incluida_corpus,
        motivo_exclusao = EXCLUDED.motivo_exclusao,
        depende_descricao = EXCLUDED.depende_descricao,
        revisar_manual  = EXCLUDED.revisar_manual,
        motivo_revisao  = EXCLUDED.motivo_revisao,
        revisado_em     = EXCLUDED.revisado_em,
        revisado_por    = EXCLUDED.revisado_por
    {guarda}
    RETURNING id
"""


def _upsert_questao(cur, *, proteger_revisada: bool, **campos) -> Optional[int]:
    """Upsert da questão pela chave natural. Devolve o id, ou None quando a linha
    existe e está protegida (revisada) — caso em que NADA é tocado."""
    guarda = "WHERE questao.revisado_em IS NULL" if proteger_revisada else ""
    cur.execute(_SQL_QUESTAO.format(guarda=guarda), campos)
    row = cur.fetchone()
    return row[0] if row else None


def _gravar_alternativas_gabarito(cur, questao_id: int, alternativas: dict,
                                  letra_correta, fonte_gab: str) -> bool:
    """Substitui alternativas + gabarito da questão (delete-then-insert idempotente).
    Gabarito só entra se a letra correta estiver entre as alternativas gravadas
    (a FK composta exige isso); devolve False se não foi gravável."""
    cur.execute("DELETE FROM gabarito WHERE questao_id = %s", (questao_id,))
    cur.execute("DELETE FROM alternativa WHERE questao_id = %s", (questao_id,))
    presentes = set()
    for letra in LETRAS:
        texto = (alternativas.get(letra) or "").strip()
        if not texto:
            continue
        cur.execute(
            "INSERT INTO alternativa (questao_id, letra, texto) VALUES (%s, %s, %s)",
            (questao_id, letra, texto),
        )
        presentes.add(letra)
    if letra_correta and letra_correta in presentes:
        cur.execute(
            "INSERT INTO gabarito (questao_id, letra_correta, fonte) VALUES (%s, %s, %s)",
            (questao_id, letra_correta, fonte_gab),
        )
        return True
    return False


def _resolver_inclusao(rev: dict, q: dict) -> tuple[bool, Optional[str]]:
    """Decide ``(incluida_corpus, motivo_exclusao)`` de uma revisão.

    Sem ``incluida_corpus`` declarado, herda o veredito do parser: uma revisão
    "confirmada OK" (só observação) não força ao corpus uma questão excluída por
    outro motivo. Reincluir exige ``incluida_corpus: true``.
    """
    incluida = rev.get("incluida_corpus", q["incluida_corpus"])
    if incluida:
        return True, None
    motivo = (rev.get("motivo_exclusao") or q.get("motivo_exclusao")
              or "excluída na revisão manual")
    return False, motivo


def carregar_questao(cur, prova_id: int, q: dict, rev: Optional[dict], fonte_gab: str) -> str:
    """Aplica a precedência (revisão > guarda-do-revisado > parser) a uma questão.
    Devolve o status: 'revisada' | 'pendente' | 'protegida' | 'gravada'."""
    base = dict(prova_id=prova_id, numero=q["numero"], lingua=q["lingua"])

    if rev is not None:
        # 1. revisão vence sobre tudo e re-carimba revisado_em; campos ausentes
        #    na revisão são herdados do parser (inclusive o veredito de inclusão).
        incluida, motivo_exc = _resolver_inclusao(rev, q)
        qid = _upsert_questao(
            cur, proteger_revisada=False, **base,
            enunciado=rev.get("enunciado", q["enunciado"]),
            anulada=rev.get("anulada", q["anulada"]),
            incluida_corpus=incluida, motivo_exclusao=motivo_exc,
            depende_descricao=rev.get("depende_descricao", q["depende_descricao"]),
            revisar_manual=q["revisar_manual"], motivo_revisao=q["motivo_revisao"],
            revisado_em=rev["revisado_em"], revisado_por=rev.get("revisado_por"),
        )
        _gravar_alternativas_gabarito(
            cur, qid, rev.get("alternativas", q["alternativas"]),
            rev.get("letra_correta", q["letra_correta"]), fonte_gab)
        return "revisada"

    if q["revisar_manual"]:
        # 3. flagueada sem revisão -> PENDENTE (fora do corpus até revisar). Não
        #    sobrescreve uma linha já revisada (proteger_revisada=True).
        qid = _upsert_questao(
            cur, proteger_revisada=True, **base,
            enunciado=q["enunciado"], anulada=q["anulada"],
            incluida_corpus=False, motivo_exclusao="pendente de revisão manual",
            depende_descricao=q["depende_descricao"],
            revisar_manual=True, motivo_revisao=q["motivo_revisao"],
            revisado_em=None, revisado_por=None,
        )
        if qid is None:
            return "protegida"
        _gravar_alternativas_gabarito(cur, qid, q["alternativas"], q["letra_correta"], fonte_gab)
        return "pendente"

    # 2. extração automática normal -> grava, mas nunca sobre uma linha revisada.
    qid = _upsert_questao(
        cur, proteger_revisada=True, **base,
        enunciado=q["enunciado"], anulada=q["anulada"],
        incluida_corpus=q["incluida_corpus"], motivo_exclusao=q["motivo_exclusao"],
        depende_descricao=q["depende_descricao"],
        revisar_manual=False, motivo_revisao=None, revisado_em=None, revisado_por=None,
    )
    if qid is None:
        return "protegida"
    _gravar_alternativas_gabarito(cur, qid, q["alternativas"], q["letra_correta"], fonte_gab)
    return "gravada"


# --- Infra -------------------------------------------------------------------


def _fonte_gabarito(saida: dict) -> str:
    arq = saida["fonte"].get("gabarito")
    return f"INEP {saida['ano']} — gabarito oficial ({arq})" if arq else f"INEP {saida['ano']}"


def confirmar_recriacao(dsn: str, assume_sim: bool) -> bool:
    """Confirmação para o DROP SCHEMA destrutivo.

    ``--sim`` pula o prompt (não interativo/CI). Sem ``--sim`` e sem terminal, aborta
    em vez de travar esperando input.
    """
    if assume_sim:
        return True
    aviso = (f"⚠ --recriar-schema vai executar DROP SCHEMA public CASCADE em "
             f"'{dsn}', APAGANDO todas as tabelas e dados. Ação irreversível.")
    if not sys.stdin.isatty():
        LOG.error("%s Sem terminal interativo — rode com --sim para confirmar.", aviso)
        return False
    LOG.warning("%s", aviso)
    return input("Digite 'sim' para confirmar: ").strip().lower() == "sim"


def recriar_schema(dsn: str, schema_path: Path) -> None:
    """Rebuild do zero: dropa tudo e reaplica db/schema.sql (via psql)."""
    LOG.info("recriando schema (DROP SCHEMA public CASCADE) …")
    subprocess.run(["psql", "-d", dsn, "-v", "ON_ERROR_STOP=1", "-q",
                    "-c", "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"], check=True)
    subprocess.run(["psql", "-d", dsn, "-v", "ON_ERROR_STOP=1", "-q",
                    "-f", str(schema_path)], check=True)
    LOG.info("schema aplicado de %s", schema_path)


def _schema_aplicado(conn) -> bool:
    return conn.execute("SELECT to_regclass('public.questao')").fetchone()[0] is not None


def _chave_ordem(k):
    # ordena chaves com lingua possivelmente None sem comparar None com str
    return (k[0], k[2], k[3], k[4] or "")


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(
        description="Carrega as provas parseadas (questões + gabarito + área) no Postgres.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=enem_benchmark"),
                   help="conninfo/URL do Postgres (ou env DATABASE_URL)")
    p.add_argument("--raw", type=Path, default=raiz / "data" / "raw",
                   help="diretório com os PDFs e o manifest.json")
    p.add_argument("--revisoes", type=Path, default=raiz / "data" / "revisoes" / "revisoes.json",
                   help="arquivo versionado com as revisões manuais")
    p.add_argument("--schema", type=Path, default=raiz / "db" / "schema.sql",
                   help="schema aplicado por --recriar-schema")
    p.add_argument("--lingua", choices=["ingles", "espanhol"], default="ingles",
                   help="língua mantida no corpus nos itens de Língua Estrangeira")
    p.add_argument("--only", type=int, nargs="+", metavar="ANO", default=None,
                   help="carrega apenas estes anos")
    p.add_argument("--recriar-schema", action="store_true",
                   help="DROP SCHEMA public CASCADE + reaplica db/schema.sql antes de carregar")
    p.add_argument("--sim", "--yes", action="store_true",
                   help="confirma operações destrutivas (--recriar-schema) sem perguntar")
    return p.parse_args(argv)


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    if not (args.raw / "manifest.json").exists():
        LOG.error("manifest não encontrado em %s — rode scripts/download_provas.py antes", args.raw)
        return 2

    if args.recriar_schema:
        if not confirmar_recriacao(args.dsn, args.sim):
            LOG.error("recriação cancelada — BD não tocado")
            return 2
        recriar_schema(args.dsn, args.schema)

    revisoes = carregar_revisoes(args.revisoes)
    LOG.info("revisões carregadas: %d", len(revisoes))

    # Parseia tudo em memória ANTES de abrir transação (falha alto, BD intacto).
    saidas = list(gerar_saidas(args.raw, args.lingua, args.only))
    if not saidas:
        LOG.error("nenhuma prova parseada de %s — abortando (BD não tocado)", args.raw)
        return 2

    contadores: Counter = Counter()
    pendentes: list = []
    revisoes_aplicadas: set = set()

    with psycopg.connect(args.dsn) as conn:
        if not _schema_aplicado(conn):
            LOG.error("schema não aplicado no BD — rode com --recriar-schema "
                      "ou: psql -d %s -f %s", args.dsn, args.schema)
            return 2
        with conn.cursor() as cur:
            area_id = _areas(cur)
            for saida in saidas:
                aid = area_id.get(saida["area"])
                if aid is None:
                    raise ValueError(f"área desconhecida no BD: {saida['area']}")
                edicao_id = _upsert_edicao(cur, saida["ano"], saida["aplicacao"])
                prova_id = _upsert_prova(cur, edicao_id, aid, saida["caderno_cor"], saida["fonte"])
                fonte_gab = _fonte_gabarito(saida)
                for q in saida["questoes"]:
                    chave = (saida["ano"], saida["aplicacao"], saida["area"], q["numero"], q["lingua"])
                    rev = revisoes.get(chave)
                    status = carregar_questao(cur, prova_id, q, rev,
                                              q.get("fonte_gabarito") or fonte_gab)
                    contadores[status] += 1
                    if rev is not None:
                        revisoes_aplicadas.add(chave)
                    if status == "pendente":
                        pendentes.append(chave + (q["motivo_revisao"],))
        # sai do `with conn` -> COMMIT (toda a carga numa transação)

    # --- relatório ---
    LOG.info("\n=== carga concluída (%d provas) ===", len(saidas))
    LOG.info("questões: %d gravadas, %d revisadas, %d pendentes, %d protegidas (revisadas, intactas)",
             contadores["gravada"], contadores["revisada"],
             contadores["pendente"], contadores["protegida"])

    if pendentes:
        LOG.warning("\n⚠ %d questões PENDENTES de revisão manual (fora do benchmark até revisar):",
                    len(pendentes))
        for ano, _apl, area, numero, lingua, motivo in sorted(pendentes, key=_chave_ordem):
            ling = f" ({lingua})" if lingua else ""
            LOG.warning("  %s %s Q%s%s — %s", ano, area, numero, ling, motivo)
        LOG.warning("  → veja tudo em: SELECT * FROM vw_revisao_pendente;")

    orfas = set(revisoes) - revisoes_aplicadas
    if orfas:
        LOG.warning("\n⚠ %d revisão(ões) do arquivo NÃO casaram com questão parseada (drift?):",
                    len(orfas))
        for chave in sorted(orfas, key=_chave_ordem):
            LOG.warning("  %s", chave)
    return 0


if __name__ == "__main__":
    sys.exit(main())
