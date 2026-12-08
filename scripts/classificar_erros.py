#!/usr/bin/env python3
"""
Etapa 6: a LLM auxiliar propõe a categoria de cada erro (taxonomia de Zhang et
al., 2025) e grava a proposta em ``classificacao_erro``.

A unidade é o par (questão, modelo) errado pela maioria das execuções (3 de 5;
2 de 3 na condição com raciocínio), o mesmo critério de erro da inferência. De cada par vai uma execução errada: a primeira
com raciocínio escrito e sem reprompt. Pares cujas execuções erradas não têm
raciocínio (o modelo só escreveu ``RESPOSTA: X``) ficam fora e são contados à
parte; respostas sem letra válida também.

É IDEMPOTENTE e RESUMÍVEL: uma proposta por (execução, modelo auxiliar), com
commit por proposta. Rodar de novo continua de onde parou.

Uso:
    python scripts/classificar_erros.py --listar-auxiliares
    python scripts/classificar_erros.py --auxiliar "Claude Sonnet 5.5" --limit 20   # piloto
    python scripts/classificar_erros.py --auxiliar "Claude Sonnet 5.5"              # lote inteiro
    python scripts/classificar_erros.py --sortear-amostra 200                       # amostra do kappa
    python scripts/classificar_erros.py --auxiliar "Claude Sonnet 5.5" --so-amostra
    python scripts/classificar_erros.py --concordancia                              # kappa × pesquisador
    python scripts/classificar_erros.py --dry-run --limit 5
"""
from __future__ import annotations

import argparse
import json
import logging
import math
import os
import random
import re
import statistics
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).resolve().parent))

from executar_llms import carregar_template  # noqa: E402
from provedores import (  # noqa: E402
    ErroDefinitivo,
    ErroProvedor,
    ProvedorLLM,
    ProvedorNaoDisponivel,
    RequisicaoLLM,
    RespostaLLM,
    motivo_indisponivel,
    obter_provedor,
)

LOG = logging.getLogger("classificar_erros")

CATEGORIAS = ("factual", "logica", "semantica", "nao_classificavel")
# Namespace do advisory lock por modelo auxiliar (TRAVA_COLETA do executar_llms é 4).
TRAVA_CLASSIFICACAO = 6


# --- Provedor falso (--dry-run) ----------------------------------------------


class ProvedorFalso(ProvedorLLM):
    nome = "falso (dry-run)"

    def responder(self, req: RequisicaoLLM) -> RespostaLLM:
        texto = json.dumps({"trecho": "", "categoria": "nao_classificavel",
                            "justificativa": "dry-run, nenhuma API foi chamada."})
        return RespostaLLM(texto=texto, tokens_entrada=0, tokens_saida=0)


# --- Funções puras -----------------------------------------------------------


@dataclass(frozen=True)
class Proposta:
    categoria: str
    trecho: str
    justificativa: str


_CERCA = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def extrair_proposta(texto: str) -> Optional[Proposta]:
    """Lê o objeto JSON da resposta. Tolera cerca de código e texto ao redor;
    devolve None se não houver JSON válido ou a categoria não for uma das quatro."""
    if not texto:
        return None
    limpo = _CERCA.sub("", texto.strip())
    ini, fim = limpo.find("{"), limpo.rfind("}")
    if ini < 0 or fim <= ini:
        return None
    try:
        obj = json.loads(limpo[ini:fim + 1])
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    categoria = str(obj.get("categoria", "")).strip().lower()
    if categoria not in CATEGORIAS:
        return None
    return Proposta(categoria=categoria,
                    trecho=str(obj.get("trecho") or "").strip(),
                    justificativa=str(obj.get("justificativa") or "").strip())


def montar_mensagens(sistema: str, usuario_tpl: str, u: dict) -> list[dict]:
    """Preenche o template com replace literal: enunciados têm chaves { }."""
    alts = u["alternativas"]
    subs = {
        "{ano}": str(u["ano"]),
        "{area}": u["area_nome"],
        "{enunciado}": u["enunciado"],
        "{alt_a}": alts.get("A", ""),
        "{alt_b}": alts.get("B", ""),
        "{alt_c}": alts.get("C", ""),
        "{alt_d}": alts.get("D", ""),
        "{alt_e}": alts.get("E", ""),
        "{gabarito}": u["letra_correta"],
        "{escolhida}": u["letra_escolhida"],
        "{cadeia}": u["cadeia_raciocinio"].strip(),
    }
    usr = usuario_tpl
    for chave, valor in subs.items():
        usr = usr.replace(chave, valor)
    return [{"role": "system", "content": sistema}, {"role": "user", "content": usr}]


def sortear_amostra(unidades: list[dict], total: int, semente: int) -> list[int]:
    """Mesmo número de erros por modelo avaliado (o kappa também é reportado por
    modelo). Modelo com menos erros que a cota entra inteiro."""
    por_modelo: dict[str, list[int]] = defaultdict(list)
    for u in unidades:
        por_modelo[u["modelo_nome"]].append(u["execucao_id"])
    cota = math.ceil(total / len(por_modelo)) if por_modelo else 0
    rng = random.Random(semente)
    escolhidos: list[int] = []
    for nome in sorted(por_modelo):
        ids = sorted(por_modelo[nome])
        escolhidos.extend(ids if len(ids) <= cota else rng.sample(ids, cota))
    return sorted(escolhidos)


def kappa_cohen(a: list[str], b: list[str]) -> Optional[float]:
    """Kappa de Cohen entre dois anotadores (mesma ordem de itens). None quando
    não há itens ou a concordância esperada é 1 (os dois usam uma só categoria)."""
    n = len(a)
    if n == 0 or n != len(b):
        return None
    observada = sum(x == y for x, y in zip(a, b)) / n
    ca, cb = Counter(a), Counter(b)
    esperada = sum(ca[c] * cb[c] for c in set(ca) | set(cb)) / (n * n)
    if esperada == 1:
        return None
    return (observada - esperada) / (1 - esperada)


def custo_usd(aux: dict, tokens_entrada: int, tokens_saida: int) -> Optional[float]:
    if aux["custo_entrada_por_milhao"] is None or aux["custo_saida_por_milhao"] is None:
        return None
    return (tokens_entrada * float(aux["custo_entrada_por_milhao"])
            + tokens_saida * float(aux["custo_saida_por_milhao"])) / 1e6


# --- Acesso ao BD ------------------------------------------------------------

SQL_UNIDADES = """
WITH exec AS (
    SELECT e.id AS execucao_id, e.questao_id, e.modelo_id, e.numero_execucao,
           r.letra_escolhida, r.cadeia_raciocinio, r.num_reapresentacoes,
           g.letra_correta,
           coalesce(btrim(r.cadeia_raciocinio), '') <> '' AS tem_cadeia
    FROM   execucao e
    JOIN   resposta r    ON r.execucao_id = e.id
    JOIN   gabarito g    ON g.questao_id  = e.questao_id
    JOIN   vw_questao vq ON vq.questao_id = e.questao_id AND vq.incluida_corpus
    WHERE  e.fase = 'inicial' AND e.status = 'concluida'
), pares AS (
    SELECT questao_id, modelo_id
    FROM   exec
    GROUP  BY questao_id, modelo_id
    HAVING 2 * count(*) FILTER (WHERE letra_escolhida IS DISTINCT FROM letra_correta) > count(*)
)
SELECT DISTINCT ON (x.questao_id, x.modelo_id)
       x.execucao_id, x.questao_id, x.modelo_id, x.numero_execucao,
       x.letra_escolhida, x.letra_correta, x.cadeia_raciocinio, x.tem_cadeia,
       m.nome AS modelo_nome, vq.ano, vq.area_codigo, vq.area_nome, vq.numero,
       q.enunciado
FROM   exec x
JOIN   pares p      USING (questao_id, modelo_id)
JOIN   modelo m     ON m.id = x.modelo_id
JOIN   vw_questao vq ON vq.questao_id = x.questao_id
JOIN   questao q    ON q.id = x.questao_id
WHERE  x.letra_escolhida IS NOT NULL AND x.letra_escolhida <> x.letra_correta
ORDER  BY x.questao_id, x.modelo_id,
          NOT x.tem_cadeia, x.num_reapresentacoes > 0, x.numero_execucao
"""


def carregar_unidades(cur) -> tuple[list[dict], int]:
    """Devolve (unidades, pares_sem_letra): uma execução por par errado pela
    maioria, e quantos pares errados só têm execuções sem letra válida."""
    cur.execute(SQL_UNIDADES)
    unidades = cur.fetchall()
    cur.execute(
        "SELECT count(*) AS n FROM ("
        "  SELECT e.questao_id, e.modelo_id FROM execucao e"
        "  JOIN resposta r ON r.execucao_id = e.id"
        "  JOIN gabarito g ON g.questao_id = e.questao_id"
        "  JOIN vw_questao vq ON vq.questao_id = e.questao_id AND vq.incluida_corpus"
        "  WHERE e.fase = 'inicial' AND e.status = 'concluida'"
        "  GROUP BY 1, 2"
        "  HAVING 2 * count(*) FILTER (WHERE r.letra_escolhida IS DISTINCT FROM g.letra_correta)"
        "         > count(*)"
        ") p")
    pares_total = cur.fetchone()["n"]
    ids = [u["questao_id"] for u in unidades]
    cur.execute("SELECT questao_id, letra, texto FROM alternativa WHERE questao_id = ANY(%s)",
                (ids,))
    alts: dict[int, dict] = defaultdict(dict)
    for row in cur.fetchall():
        alts[row["questao_id"]][row["letra"]] = row["texto"]
    for u in unidades:
        u["alternativas"] = alts[u["questao_id"]]
    return unidades, pares_total - len(unidades)


def selecionar_auxiliar(cur, chave: str) -> dict:
    cur.execute("SELECT * FROM modelo_auxiliar WHERE lower(nome) = lower(%s) "
                "OR lower(identificador_api) = lower(%s)", (chave, chave))
    aux = cur.fetchone()
    if aux is None:
        cur.execute("SELECT nome FROM modelo_auxiliar ORDER BY id")
        disp = ", ".join(r["nome"] for r in cur.fetchall())
        raise ValueError(f"modelo auxiliar '{chave}' não encontrado. Disponíveis: {disp}")
    return aux


def gravar_proposta(cur, *, execucao_id: int, aux_id: int, p: Proposta,
                    resp: RespostaLLM, iniciada_em: datetime) -> None:
    cur.execute(
        "INSERT INTO classificacao_erro (execucao_id, categoria, classificado_por, "
        "modelo_auxiliar_id, trecho_erro, justificativa, texto_bruto, tokens_entrada, "
        "tokens_saida, modelo_retornado, motivo_parada, iniciada_em) "
        "VALUES (%s, %s, 'llm_auxiliar', %s, %s, %s, %s, %s, %s, %s, %s, %s) "
        "ON CONFLICT DO NOTHING",
        (execucao_id, p.categoria, aux_id, p.trecho or None, p.justificativa or None,
         resp.texto, resp.tokens_entrada, resp.tokens_saida, resp.modelo_retornado,
         resp.motivo_parada, iniciada_em),
    )


# --- Chamada -----------------------------------------------------------------


@dataclass
class Resultado:
    unidade: dict
    proposta: Optional[Proposta] = None
    resposta: Optional[RespostaLLM] = None
    erro: Optional[Exception] = None
    iniciada_em: Optional[datetime] = None
    segundos: float = 0.0
    tokens_entrada: int = 0
    tokens_saida: int = 0


def classificar(provedor: ProvedorLLM, aux: dict, mensagens: list[dict], unidade: dict, *,
                max_tokens: int, tentativas: int, parar: threading.Event) -> Resultado:
    """Chama a LLM auxiliar; se a resposta não trouxer o JSON pedido, repete a
    chamada do zero (sem histórico) até ``tentativas`` vezes. Tokens de todas as
    tentativas entram no custo."""
    res = Resultado(unidade=unidade, iniciada_em=datetime.now(timezone.utc))
    if parar.is_set():
        res.erro = ErroProvedor("interrompido")
        return res
    t0 = time.monotonic()
    req = RequisicaoLLM(identificador_api=aux["identificador_api"], mensagens=mensagens,
                        max_tokens=max_tokens, parametros_extra=aux["parametros_api"])
    try:
        for _ in range(tentativas):
            resp = provedor.responder(req)
            res.resposta = resp
            res.tokens_entrada += resp.tokens_entrada or 0
            res.tokens_saida += resp.tokens_saida or 0
            res.proposta = extrair_proposta(resp.texto)
            if res.proposta is not None:
                break
    except ErroProvedor as e:
        res.erro = e
    res.segundos = time.monotonic() - t0
    return res


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(
        description="LLM auxiliar propõe a categoria de cada erro (etapa 6).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=enem_benchmark"),
                   help="conninfo/URL do Postgres (ou env DATABASE_URL)")
    p.add_argument("--prompt", type=Path, default=raiz / "prompts" / "classificacao_erro.txt",
                   help="template do prompt (seções [SYSTEM]/[USER])")
    p.add_argument("--auxiliar", metavar="NOME|ID",
                   help="modelo auxiliar (tabela modelo_auxiliar), por nome ou identificador_api")
    p.add_argument("--listar-auxiliares", action="store_true",
                   help="lista os modelos auxiliares e se cada um pode rodar")
    p.add_argument("--sortear-amostra", type=int, metavar="N",
                   help="sorteia a amostra do kappa (N erros, cota igual por modelo) e sai")
    p.add_argument("--concordancia", action="store_true",
                   help="kappa de cada auxiliar contra o pesquisador na amostra e sai")
    p.add_argument("--so-amostra", action="store_true",
                   help="classifica só os erros da amostra do kappa")
    p.add_argument("--modelo", nargs="+", metavar="NOME", default=None,
                   help="restringe aos erros destes modelos avaliados")
    p.add_argument("--area", choices=["LC", "CH", "CN", "MT"], default=None)
    p.add_argument("--limit", type=int, default=None, metavar="N",
                   help="no máximo N erros, sorteados com --semente (piloto)")
    p.add_argument("--semente", type=int, default=0,
                   help="semente do sorteio da ordem, do --limit e da amostra")
    p.add_argument("--paralelo", type=int, default=4, metavar="N",
                   help="chamadas simultâneas à API")
    p.add_argument("--max-tokens", type=int, default=16000,
                   help="limite de saída por chamada, raciocínio incluído")
    p.add_argument("--tentativas", type=int, default=2,
                   help="chamadas por erro quando a resposta não traz o JSON pedido")
    p.add_argument("--max-erros-seguidos", type=int, default=10, metavar="N",
                   help="interrompe após N falhas de API seguidas (saldo esgotado etc.)")
    p.add_argument("--dry-run", action="store_true",
                   help="provedor falso e sem gravar no banco")
    return p.parse_args(argv)


def _listar_auxiliares(cur) -> None:
    cur.execute("SELECT * FROM modelo_auxiliar ORDER BY id")
    LOG.info("%-18s %-10s %-20s %-14s %s", "auxiliar", "provedor", "identificador_api",
             "US$/M ent/saí", "rodável?")
    for a in cur.fetchall():
        motivo = motivo_indisponivel(a["provedor"])
        LOG.info("%-18s %-10s %-20s %5s / %-6s %s", a["nome"], a["provedor"],
                 a["identificador_api"], a["custo_entrada_por_milhao"],
                 a["custo_saida_por_milhao"], "sim" if motivo is None else f"não — {motivo}")


def _sortear(cur, conn, unidades: list[dict], total: int, semente: int) -> int:
    cur.execute("SELECT count(*) AS n FROM amostra_concordancia")
    if cur.fetchone()["n"]:
        LOG.error("a amostra já foi sorteada; ela é fixa (apague amostra_concordancia "
                  "à mão se quiser mesmo refazer)")
        return 2
    # Erros que já têm proposta (o piloto) ficam fora: o pesquisador pode tê-las
    # visto, e a anotação da amostra é às cegas.
    cur.execute("SELECT DISTINCT execucao_id FROM classificacao_erro")
    vistas = {r["execucao_id"] for r in cur.fetchall()}
    candidatas = [u for u in unidades if u["tem_cadeia"] and u["execucao_id"] not in vistas]
    ids = sortear_amostra(candidatas, total, semente)
    with conn.transaction():
        cur.executemany("INSERT INTO amostra_concordancia (execucao_id, semente) VALUES (%s, %s)",
                        [(i, semente) for i in ids])
    LOG.info("amostra sorteada: %d erros (semente %d; %d com proposta prévia excluídos)",
             len(ids), semente, len(vistas))
    sorteadas = set(ids)
    for nome, n in sorted(Counter(u["modelo_nome"] for u in candidatas
                                  if u["execucao_id"] in sorteadas).items()):
        LOG.info("  %-30s %d", nome, n)
    return 0


def ids_piloto(cur) -> list[int]:
    """Erros do piloto: os que mais de um auxiliar classificou, fora da amostra."""
    cur.execute("SELECT execucao_id FROM classificacao_erro "
                "WHERE classificado_por = 'llm_auxiliar' "
                "AND execucao_id NOT IN (SELECT execucao_id FROM amostra_concordancia) "
                "GROUP BY 1 HAVING count(DISTINCT modelo_auxiliar_id) > 1 ORDER BY 1")
    return [r["execucao_id"] for r in cur.fetchall()]


def _concordancia(cur) -> int:
    cur.execute("SELECT execucao_id FROM amostra_concordancia ORDER BY 1")
    conjuntos = {"amostra do kappa": [r["execucao_id"] for r in cur.fetchall()],
                 "piloto": ids_piloto(cur)}
    for nome_conjunto, ids in conjuntos.items():
        if ids:
            _concordancia_conjunto(cur, nome_conjunto, ids)
    return 0


def _concordancia_conjunto(cur, nome_conjunto: str, ids: list[int]) -> None:
    cur.execute("""
        SELECT e.id AS execucao_id, m.nome AS modelo_nome,
               coalesce(p.categoria_cega, p.categoria)::text AS pesquisador,
               x.nome AS auxiliar, l.categoria::text AS llm
        FROM   execucao e
        JOIN   modelo m   ON m.id = e.modelo_id
        JOIN   classificacao_erro p ON p.execucao_id = e.id
                                   AND p.classificado_por = 'pesquisador'
        JOIN   classificacao_erro l ON l.execucao_id = e.id
                                   AND l.classificado_por = 'llm_auxiliar'
        JOIN   modelo_auxiliar x ON x.id = l.modelo_auxiliar_id
        WHERE  e.id = ANY(%s)
        ORDER  BY e.id""", (ids,))
    linhas = cur.fetchall()
    cur.execute("SELECT count(*) AS n FROM classificacao_erro WHERE classificado_por = "
                "'pesquisador' AND execucao_id = ANY(%s)", (ids,))
    anotadas = cur.fetchone()["n"]
    LOG.info("\n=== %s: %d erros, %d anotados pelo pesquisador ===", nome_conjunto, len(ids),
             anotadas)
    por_aux: dict[str, list[dict]] = defaultdict(list)
    for l in linhas:
        por_aux[l["auxiliar"]].append(l)
    for aux, ls in sorted(por_aux.items()):
        k = kappa_cohen([l["pesquisador"] for l in ls], [l["llm"] for l in ls])
        acordo = sum(l["pesquisador"] == l["llm"] for l in ls) / len(ls)
        LOG.info("\n%s: n = %d | concordância %.1f%% | kappa %s", aux, len(ls), 100 * acordo,
                 "—" if k is None else f"{k:.3f}")
        LOG.info("  %-20s %s", "pesquisador \\ llm", " ".join(f"{c[:9]:>9}" for c in CATEGORIAS))
        matriz = Counter((l["pesquisador"], l["llm"]) for l in ls)
        for c in CATEGORIAS:
            LOG.info("  %-20s %s", c, " ".join(f"{matriz[c, d]:>9}" for d in CATEGORIAS))
        if len(ls) < 100:
            continue
        por_modelo: dict[str, list[dict]] = defaultdict(list)
        for l in ls:
            por_modelo[l["modelo_nome"]].append(l)
        for nome, lm in sorted(por_modelo.items()):
            km = kappa_cohen([l["pesquisador"] for l in lm], [l["llm"] for l in lm])
            LOG.info("  %-30s n = %3d | kappa %s", nome, len(lm),
                     "—" if km is None else f"{km:.3f}")


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    sistema, usuario_tpl = carregar_template(args.prompt)

    with psycopg.connect(args.dsn, row_factory=dict_row) as conn:
        conn.autocommit = True
        with conn.cursor() as cur:
            if args.listar_auxiliares:
                _listar_auxiliares(cur)
                return 0
            if args.concordancia:
                return _concordancia(cur)

            unidades, pares_sem_letra = carregar_unidades(cur)
            sem_cadeia = [u for u in unidades if not u["tem_cadeia"]]
            LOG.info("pares errados pela maioria: %d | sem raciocínio: %d | sem letra válida: %d",
                     len(unidades) + pares_sem_letra, len(sem_cadeia), pares_sem_letra)
            if sem_cadeia:
                LOG.info("  sem raciocínio por modelo: %s",
                         dict(Counter(u["modelo_nome"] for u in sem_cadeia)))

            if args.sortear_amostra:
                return _sortear(cur, conn, unidades, args.sortear_amostra, args.semente)

            if not args.auxiliar:
                LOG.error("informe --auxiliar (veja --listar-auxiliares)")
                return 2
            try:
                aux = selecionar_auxiliar(cur, args.auxiliar)
            except ValueError as e:
                LOG.error("%s", e)
                return 2

            alvo = [u for u in unidades if u["tem_cadeia"]]
            if args.so_amostra:
                cur.execute("SELECT execucao_id FROM amostra_concordancia")
                amostra = {r["execucao_id"] for r in cur.fetchall()}
                alvo = [u for u in alvo if u["execucao_id"] in amostra]
            if args.modelo:
                nomes = {n.lower() for n in args.modelo}
                alvo = [u for u in alvo if u["modelo_nome"].lower() in nomes]
            if args.area:
                alvo = [u for u in alvo if u["area_codigo"] == args.area]
            cur.execute("SELECT execucao_id FROM classificacao_erro WHERE modelo_auxiliar_id = %s",
                        (aux["id"],))
            feitas = {r["execucao_id"] for r in cur.fetchall()}
            # Sorteio da ordem: o --limit do piloto pega erros de todos os modelos e
            # áreas, e não os primeiros de um ano.
            random.Random(args.semente).shuffle(alvo)
            ja_feitas = sum(1 for u in alvo if u["execucao_id"] in feitas)
            if args.limit:
                alvo = alvo[:args.limit]
            pendentes = [u for u in alvo if u["execucao_id"] not in feitas]
            LOG.info("auxiliar: %s (%s) | a classificar: %d | já classificadas: %d%s",
                     aux["nome"], aux["identificador_api"], len(pendentes), ja_feitas,
                     "  [DRY-RUN]" if args.dry_run else "")
            if not pendentes:
                return 0

            if args.dry_run:
                provedor: ProvedorLLM = ProvedorFalso()
            else:
                try:
                    provedor = obter_provedor(aux["provedor"])
                except ProvedorNaoDisponivel as e:
                    LOG.error("✗ %s: %s", aux["nome"], e.motivo)
                    return 2
                cur.execute("SELECT pg_try_advisory_lock(%s, %s) AS ok",
                            (TRAVA_CLASSIFICACAO, aux["id"]))
                if not cur.fetchone()["ok"]:
                    LOG.error("✗ %s já está classificando em outro processo", aux["nome"])
                    return 2

            parar = threading.Event()
            cont: Counter = Counter()
            categorias: Counter = Counter()
            latencias: list[float] = []
            tok_ent = tok_sai = 0
            seguidos = 0
            motivo_parada: Optional[str] = None
            t0 = time.monotonic()
            with ThreadPoolExecutor(max_workers=args.paralelo) as pool:
                futuros = [pool.submit(classificar, provedor, aux,
                                       montar_mensagens(sistema, usuario_tpl, u), u,
                                       max_tokens=args.max_tokens, tentativas=args.tentativas,
                                       parar=parar)
                           for u in pendentes]
                for n, fut in enumerate(as_completed(futuros), start=1):
                    if n % 25 == 0:
                        LOG.info("  %d/%d (%.0f s)", n, len(pendentes), time.monotonic() - t0)
                    res = fut.result()
                    u = res.unidade
                    tok_ent += res.tokens_entrada
                    tok_sai += res.tokens_saida
                    if res.erro is not None:
                        if parar.is_set():
                            cont["nao_enviada"] += 1
                            continue
                        cont["erro_api"] += 1
                        seguidos += 1
                        LOG.warning("  erro %s %d Q%s: %s", u["modelo_nome"], u["ano"],
                                    u["numero"], res.erro)
                        if isinstance(res.erro, ErroDefinitivo) or seguidos >= args.max_erros_seguidos:
                            motivo_parada = str(res.erro)
                            parar.set()
                        continue
                    seguidos = 0
                    latencias.append(res.segundos)
                    if res.proposta is None:
                        cont["sem_json"] += 1
                        LOG.warning("  sem JSON válido: %s %d Q%s (motivo de parada: %s)",
                                    u["modelo_nome"], u["ano"], u["numero"],
                                    res.resposta.motivo_parada if res.resposta else None)
                        continue
                    if not args.dry_run:
                        with conn.transaction():
                            gravar_proposta(cur, execucao_id=u["execucao_id"], aux_id=aux["id"],
                                            p=res.proposta, resp=res.resposta,
                                            iniciada_em=res.iniciada_em)
                    cont["gravada"] += 1
                    categorias[res.proposta.categoria] += 1

            total_s = time.monotonic() - t0
            LOG.info("\n%s: %d %s, %d sem JSON válido, %d erros de API, %d não enviadas",
                     aux["nome"], cont["gravada"], "simuladas" if args.dry_run else "gravadas",
                     cont["sem_json"], cont["erro_api"], cont["nao_enviada"])
            LOG.info("categorias: %s", dict(categorias))
            if latencias:
                LOG.info("tempo total: %.0f s | por chamada: mediana %.1f s, máx. %.1f s "
                         "(paralelo = %d)", total_s, statistics.median(latencias),
                         max(latencias), args.paralelo)
            feitos = cont["gravada"] + cont["sem_json"]
            custo = custo_usd(aux, tok_ent, tok_sai)
            if feitos:
                LOG.info("tokens: entrada %d (%.0f/erro), saída %d (%.0f/erro)%s",
                         tok_ent, tok_ent / feitos, tok_sai, tok_sai / feitos,
                         f" | custo: US$ {custo:.4f}" if custo is not None else "")
            if motivo_parada:
                LOG.error("✗ interrompido: %s (rode de novo para continuar)", motivo_parada)
                return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
