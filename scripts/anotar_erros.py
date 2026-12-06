#!/usr/bin/env python3
"""
Etapa 6: interface local para o pesquisador anotar a categoria dos erros e
gravar em ``classificacao_erro`` (classificado_por = 'pesquisador').

Três modos:

- ``cego``: os erros da amostra do kappa (``amostra_concordancia``). A página
  não recebe proposta de LLM nem o nome do modelo avaliado. Para estes erros o
  rótulo às cegas é também o rótulo final.
- ``piloto``: os erros que mais de um auxiliar classificou (o piloto), também
  às cegas, para comparar os auxiliares entre si.
- ``revisao``: os demais erros com proposta do ``--auxiliar``. A página mostra a
  proposta e o pesquisador confirma ou corrige. Os erros da amostra não entram,
  para o rótulo às cegas não ser sobrescrito.

Os itens seguem a ordem (ano, área, número), para acompanhar o PDF da prova.
Reanotar um item substitui o rótulo anterior; ``iniciada_em`` guarda a primeira
abertura, e ``anotada_em`` a última gravação.

Uso:
    python scripts/anotar_erros.py                                   # modo cego
    python scripts/anotar_erros.py --modo piloto
    python scripts/anotar_erros.py --modo revisao --auxiliar "Claude Sonnet 5.5"
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import webbrowser
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv

load_dotenv()
sys.path.insert(0, str(Path(__file__).resolve().parent))

from classificar_erros import (  # noqa: E402
    CATEGORIAS,
    carregar_unidades,
    ids_piloto,
    selecionar_auxiliar,
)

LOG = logging.getLogger("anotar_erros")
PAGINA = Path(__file__).resolve().with_suffix(".html")
ORDEM_AREA = {"LC": 0, "CH": 1, "CN": 2, "MT": 3}

SQL_GRAVAR = """
INSERT INTO classificacao_erro (execucao_id, categoria, classificado_por, trecho_erro,
                                observacao, iniciada_em)
VALUES (%s, %s, 'pesquisador', %s, %s, %s)
ON CONFLICT ON CONSTRAINT classificacao_erro_execucao_id_classificado_por_modelo_auxi_key
DO UPDATE SET categoria   = EXCLUDED.categoria,
              trecho_erro = EXCLUDED.trecho_erro,
              observacao  = EXCLUDED.observacao,
              iniciada_em = coalesce(classificacao_erro.iniciada_em, EXCLUDED.iniciada_em),
              anotada_em  = now()
"""


def chave_ordem(u: dict) -> tuple:
    return (u["ano"], ORDEM_AREA.get(u["area_codigo"], 9), u["numero"], u["execucao_id"])


def validar_anotacao(corpo: dict, permitidos: set[int]) -> tuple[int, str, Optional[str],
                                                                   Optional[str], Optional[datetime]]:
    """Confere o corpo do POST e devolve os campos a gravar; ValueError se inválido."""
    try:
        execucao_id = int(corpo["execucao_id"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("execucao_id ausente ou inválido")
    if execucao_id not in permitidos:
        raise ValueError(f"execução {execucao_id} não pertence a este modo")
    categoria = str(corpo.get("categoria") or "")
    if categoria not in CATEGORIAS:
        raise ValueError(f"categoria inválida: {categoria!r}")
    trecho = (corpo.get("trecho") or "").strip() or None
    observacao = (corpo.get("observacao") or "").strip() or None
    aberta = corpo.get("aberta_em")
    try:
        iniciada = datetime.fromisoformat(aberta.replace("Z", "+00:00")) if aberta else None
    except (AttributeError, ValueError):
        iniciada = None
    return execucao_id, categoria, trecho, observacao, iniciada


class Anotador:
    """Estado do servidor: itens do modo (carregados uma vez) e a conexão."""

    def __init__(self, conn: psycopg.Connection, modo: str, aux: Optional[dict]):
        self.conn, self.modo, self.aux = conn, modo, aux
        self.trava = threading.Lock()
        with conn.cursor() as cur:
            unidades, _ = carregar_unidades(cur)
            cur.execute("SELECT execucao_id FROM amostra_concordancia")
            amostra = {r["execucao_id"] for r in cur.fetchall()}
            self.propostas: dict[int, dict] = {}
            if modo == "cego":
                itens = [u for u in unidades if u["execucao_id"] in amostra]
            elif modo == "piloto":
                piloto = set(ids_piloto(cur))
                itens = [u for u in unidades if u["execucao_id"] in piloto]
            else:
                cur.execute("SELECT execucao_id, categoria::text AS categoria, trecho_erro, "
                            "justificativa FROM classificacao_erro WHERE modelo_auxiliar_id = %s",
                            (aux["id"],))
                self.propostas = {r["execucao_id"]: r for r in cur.fetchall()}
                itens = [u for u in unidades
                         if u["execucao_id"] in self.propostas and u["execucao_id"] not in amostra]
        self.itens = sorted(itens, key=chave_ordem)
        self.por_id = {u["execucao_id"]: u for u in self.itens}

    def _anotacoes(self) -> dict[int, dict]:
        with self.trava, self.conn.cursor() as cur:
            cur.execute("SELECT execucao_id, categoria::text AS categoria, trecho_erro, observacao "
                        "FROM classificacao_erro WHERE classificado_por = 'pesquisador' "
                        "AND execucao_id = ANY(%s)", (list(self.por_id),))
            return {r["execucao_id"]: r for r in cur.fetchall()}

    def estado(self) -> dict:
        feitas = self._anotacoes()
        return {
            "modo": self.modo,
            "auxiliar": self.aux["nome"] if self.aux else None,
            "categorias": list(CATEGORIAS),
            "itens": [{"execucao_id": u["execucao_id"], "ano": u["ano"],
                       "area": u["area_codigo"], "numero": u["numero"],
                       "categoria": feitas.get(u["execucao_id"], {}).get("categoria")}
                      for u in self.itens],
        }

    def item(self, execucao_id: int) -> Optional[dict]:
        u = self.por_id.get(execucao_id)
        if u is None:
            return None
        atual = self._anotacoes().get(execucao_id)
        dados = {
            "execucao_id": execucao_id, "ano": u["ano"], "area": u["area_codigo"],
            "area_nome": u["area_nome"], "numero": u["numero"], "enunciado": u["enunciado"],
            "alternativas": u["alternativas"], "gabarito": u["letra_correta"],
            "escolhida": u["letra_escolhida"], "cadeia": u["cadeia_raciocinio"],
            "anotacao": atual,
        }
        if self.modo == "revisao":
            p = self.propostas[execucao_id]
            dados["proposta"] = {"categoria": p["categoria"], "trecho": p["trecho_erro"],
                                 "justificativa": p["justificativa"]}
        return dados

    def gravar(self, corpo: dict) -> None:
        campos = validar_anotacao(corpo, set(self.por_id))
        with self.trava, self.conn.cursor() as cur:
            cur.execute(SQL_GRAVAR, campos)


def criar_handler(anotador: Anotador):
    class Handler(BaseHTTPRequestHandler):
        def _json(self, dados, status=HTTPStatus.OK):
            corpo = json.dumps(dados, ensure_ascii=False).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/":
                corpo = PAGINA.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(corpo)))
                self.end_headers()
                self.wfile.write(corpo)
            elif url.path == "/api/estado":
                self._json(anotador.estado())
            elif url.path == "/api/item":
                try:
                    dados = anotador.item(int(parse_qs(url.query)["id"][0]))
                except (KeyError, ValueError):
                    dados = None
                if dados is None:
                    self._json({"erro": "item não encontrado"}, HTTPStatus.NOT_FOUND)
                else:
                    self._json(dados)
            else:
                self._json({"erro": "rota desconhecida"}, HTTPStatus.NOT_FOUND)

        def do_POST(self):
            if urlparse(self.path).path != "/api/anotar":
                self._json({"erro": "rota desconhecida"}, HTTPStatus.NOT_FOUND)
                return
            try:
                tamanho = int(self.headers.get("Content-Length", 0))
                anotador.gravar(json.loads(self.rfile.read(tamanho) or b"{}"))
            except (ValueError, json.JSONDecodeError) as e:
                self._json({"erro": str(e)}, HTTPStatus.BAD_REQUEST)
                return
            self._json({"ok": True})

        def log_message(self, fmt, *args):
            LOG.debug(fmt, *args)

    return Handler


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Anotação dos erros pelo pesquisador (etapa 6).")
    p.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=enem_benchmark"))
    p.add_argument("--modo", choices=["cego", "piloto", "revisao"], default="cego")
    p.add_argument("--auxiliar", metavar="NOME|ID",
                   help="no modo revisao, o modelo auxiliar cujas propostas são revisadas")
    p.add_argument("--porta", type=int, default=8765)
    p.add_argument("--sem-navegador", action="store_true", help="não abre o navegador")
    return p.parse_args(argv)


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    if args.modo == "revisao" and not args.auxiliar:
        LOG.error("o modo revisao precisa de --auxiliar")
        return 2
    with psycopg.connect(args.dsn, row_factory=dict_row, autocommit=True) as conn:
        aux = None
        if args.auxiliar:
            with conn.cursor() as cur:
                try:
                    aux = selecionar_auxiliar(cur, args.auxiliar)
                except ValueError as e:
                    LOG.error("%s", e)
                    return 2
        if args.modo != "revisao" and aux is not None:
            LOG.error("o modo %s é às cegas e não usa --auxiliar", args.modo)
            return 2
        anotador = Anotador(conn, args.modo, aux)
        if not anotador.itens:
            LOG.error("nenhum item para o modo %s (a amostra foi sorteada? o auxiliar já "
                      "classificou?)", args.modo)
            return 2
        servidor = ThreadingHTTPServer(("127.0.0.1", args.porta), criar_handler(anotador))
        url = f"http://127.0.0.1:{args.porta}/"
        LOG.info("modo %s: %d itens | %s  (Ctrl+C encerra)", args.modo, len(anotador.itens), url)
        if not args.sem_navegador:
            webbrowser.open(url)
        try:
            servidor.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            servidor.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
