#!/usr/bin/env python3
"""
Etapa 4 da POC: submete o corpus às LLMs e persiste as respostas (ADR-006).

Lê o corpus do Postgres (``incluida_corpus = true`` e com gabarito), monta o prompt
zero-shot CoT (``prompts/zero_shot_cot.txt``), chama o adaptador do provedor
(scripts/provedores/) e grava ``execucao`` + ``resposta``. A extração da letra e o
reprompt vivem aqui, iguais para todo modelo (benchmark justo).

É IDEMPOTENTE e RESUMÍVEL: cada execução é uma linha única
(questao, modelo, fase, numero_execucao) e o commit é por execução. Um par
(questão, modelo) com as 5 concluídas é pulado; um par incompleto (erro ou
interrupção no meio) é refeito inteiro, para as 5 seguirem consecutivas. Difere da transação única do carregar_bd de propósito — o trabalho aqui
é externo, longo e custoso.

Uso:
    python scripts/executar_llms.py --modelo "GPT-4o mini"   # POC (precisa OPENAI_API_KEY)
    python scripts/executar_llms.py --dry-run --limit 5      # testa o fluxo sem chave/custo
    python scripts/executar_llms.py --listar-modelos         # modelos do BD e se podem rodar
"""
from __future__ import annotations

import argparse
import logging
import os
import random
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Optional

import psycopg
from psycopg.rows import dict_row
from dotenv import load_dotenv

# Carrega o .env da raiz do projeto para o ambiente, se existir. Diferente de
# projetos JS, o Python não lê o .env sozinho: sem isto as chaves precisariam ser
# exportadas no shell. Variáveis já presentes no ambiente têm precedência (não
# são sobrescritas pelo .env).
load_dotenv()

# Diretório dos scripts no sys.path: o pacote-irmão provedores importa de qualquer cwd ou via -m.
sys.path.insert(0, str(Path(__file__).resolve().parent))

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

LOG = logging.getLogger("executar_llms")

# Namespace do advisory lock por modelo (pg_try_advisory_lock(TRAVA_COLETA, modelo_id)).
TRAVA_COLETA = 4

# Instrução enviada num reprompt, quando a resposta não trouxe letra válida.
INSTRUCAO_REPROMPT = (
    "Sua resposta não terminou no formato pedido. Responda escolhendo uma única "
    "alternativa, em uma última linha, exatamente assim:\nRESPOSTA: <letra>\n"
    "onde <letra> é uma de A, B, C, D ou E."
)


# --- Provedor falso (--dry-run): exercita o fluxo sem chave nem custo ---------


class ProvedorFalso(ProvedorLLM):
    """Devolve sempre uma CoT curta terminando em ``RESPOSTA: A``."""

    nome = "falso (dry-run)"

    def responder(self, req: RequisicaoLLM) -> RespostaLLM:
        texto = (
            "Vamos pensar passo a passo. (resposta simulada — dry-run, "
            "nenhuma API foi chamada.)\nRESPOSTA: A"
        )
        return RespostaLLM(texto=texto, tokens_entrada=0, tokens_saida=0)


# --- Extração da letra (parser, função pura e testável) ----------------------

_ANCORA = re.compile(r"RESPOSTA\s*:?\s*\(?\s*([A-E])\b", re.IGNORECASE)
_ALTERNATIVA = re.compile(r"ALTERNATIVA\s*:?\s*\(?\s*([A-E])\b", re.IGNORECASE)
_LETRA_ISOLADA = re.compile(r"^\(?\s*([A-E])\s*\)?[.)]?\s*$", re.IGNORECASE)


def extrair_letra(texto: str) -> tuple[Optional[str], str]:
    """Extrai a alternativa (A–E) da saída do modelo.

    Devolve ``(letra | None, cadeia_raciocinio)``. Ancorado em ``RESPOSTA: <letra>``
    (formato do prompt), com fallbacks tolerantes: ``ALTERNATIVA X`` e uma última
    linha contendo só a letra. A cadeia de raciocínio é o texto antes da âncora.
    """
    if not texto:
        return None, ""
    for padrao in (_ANCORA, _ALTERNATIVA):
        achados = list(padrao.finditer(texto))
        if achados:
            m = achados[-1]  # a última ocorrência é a resposta final
            return m.group(1).upper(), texto[: m.start()].strip()
    linhas = [l for l in texto.splitlines() if l.strip()]
    if linhas:
        m = _LETRA_ISOLADA.match(linhas[-1].strip())
        if m:
            return m.group(1).upper(), "\n".join(linhas[:-1]).strip()
    return None, texto.strip()


# --- Template do prompt ------------------------------------------------------


def carregar_template(caminho: Path) -> tuple[str, str]:
    """Lê prompts/zero_shot_cot.txt: ignora linhas ``#`` e separa [SYSTEM]/[USER]."""
    sistema: list[str] = []
    usuario: list[str] = []
    alvo: Optional[list] = None
    for linha in caminho.read_text(encoding="utf-8").splitlines():
        if linha.lstrip().startswith("#"):
            continue
        marca = linha.strip().upper()
        if marca == "[SYSTEM]":
            alvo = sistema
            continue
        if marca == "[USER]":
            alvo = usuario
            continue
        if alvo is not None:
            alvo.append(linha)
    sis, usr = "\n".join(sistema).strip(), "\n".join(usuario).strip()
    if not sis or not usr:
        raise ValueError(f"template {caminho} precisa ter as seções [SYSTEM] e [USER]")
    return sis, usr


def montar_mensagens(sistema_tpl: str, usuario_tpl: str, q: dict, alts: dict) -> list[dict]:
    """Preenche os placeholders do template com a questão. Usa replace literal
    (não str.format) porque enunciados de ENEM têm chaves { } (conjuntos, LaTeX)."""
    usr = usuario_tpl
    subs = {
        "{ano}": str(q["ano"]),
        "{area}": q["area_nome"],
        "{enunciado}": q["enunciado"],
        "{alt_a}": alts.get("A", ""),
        "{alt_b}": alts.get("B", ""),
        "{alt_c}": alts.get("C", ""),
        "{alt_d}": alts.get("D", ""),
        "{alt_e}": alts.get("E", ""),
    }
    for chave, valor in subs.items():
        usr = usr.replace(chave, valor)
    return [
        {"role": "system", "content": sistema_tpl},
        {"role": "user", "content": usr},
    ]


# --- Acesso ao BD ------------------------------------------------------------


def selecionar_modelos(cur, filtros: Optional[list[str]]) -> list[dict]:
    """Modelos do BD filtrados por nome ou código (case-insensitive); sem filtro,
    só os principais. Levanta ValueError se algum filtro não casar."""
    cur.execute(
        "SELECT id, nome, provedor, identificador_api, codigo, principal, max_tokens, "
        "expoe_logprobs, parametros_api FROM modelo ORDER BY nome"
    )
    todos = cur.fetchall()
    if not filtros:
        return [m for m in todos if m["principal"]]
    por_chave = {}
    for m in todos:
        por_chave[m["nome"].lower()] = m
        por_chave[m["codigo"].lower()] = m
    escolhidos, ausentes = {}, []
    for f in filtros:
        m = por_chave.get(f.lower())
        if m is None:
            ausentes.append(f)
        else:
            escolhidos[m["id"]] = m
    if ausentes:
        disp = ", ".join(f"{m['nome']} ({m['codigo']})" for m in todos)
        raise ValueError(f"modelo(s) não encontrado(s): {', '.join(ausentes)}. Disponíveis: {disp}")
    return list(escolhidos.values())


def carregar_corpus(cur, only: Optional[list[int]], area: Optional[str],
                    limite: Optional[int]) -> list[dict]:
    """Questões do corpus (incluida_corpus + gabarito), com alternativas.

    Construída sobre ``vw_questao`` para a definição de corpus ficar num lugar só;
    a view não traz o enunciado, daí o join extra com questao.
    """
    sql = [
        "SELECT vq.questao_id AS id, vq.ano, vq.area_codigo, vq.area_nome,",
        "       vq.numero, vq.lingua, q.enunciado",
        "FROM   vw_questao vq",
        "JOIN   questao  q ON q.id = vq.questao_id",
        "JOIN   gabarito g ON g.questao_id = vq.questao_id",
        "WHERE  vq.incluida_corpus",
    ]
    params: list = []
    if only:
        sql.append("AND vq.ano = ANY(%s)")
        params.append(list(only))
    if area:
        sql.append("AND vq.area_codigo = %s")
        params.append(area.upper())
    sql.append("ORDER BY vq.ano, vq.area_codigo, vq.numero")
    if limite:
        sql.append("LIMIT %s")
        params.append(limite)
    cur.execute("\n".join(sql), params)
    questoes = cur.fetchall()
    if not questoes:
        return []
    ids = [q["id"] for q in questoes]
    cur.execute(
        "SELECT questao_id, letra, texto FROM alternativa WHERE questao_id = ANY(%s)",
        (ids,),
    )
    por_questao: dict[int, dict] = {qid: {} for qid in ids}
    for row in cur.fetchall():
        por_questao[row["questao_id"]][row["letra"]] = row["texto"]
    for q in questoes:
        q["alternativas"] = por_questao.get(q["id"], {})
    return questoes


def garantir_execucao(cur, *, questao_id: int, modelo_id: int, fase: str,
                      numero: int, temperatura: float, semente: int) -> tuple[int, bool]:
    """Garante a linha de execucao (idempotente). Devolve (id, ja_concluida).
    Se já existe concluída, não toca. Se pendente/erro, reseta para reexecutar."""
    cur.execute(
        "SELECT id, status FROM execucao "
        "WHERE questao_id=%s AND modelo_id=%s AND fase=%s AND numero_execucao=%s",
        (questao_id, modelo_id, fase, numero),
    )
    row = cur.fetchone()
    if row is not None:
        if row["status"] == "concluida":
            return row["id"], True
        cur.execute("DELETE FROM resposta WHERE execucao_id=%s", (row["id"],))
        cur.execute(
            "UPDATE execucao SET status='pendente', temperatura=%s, semente=%s, "
            "iniciada_em=now(), finalizada_em=NULL WHERE id=%s",
            (temperatura, semente, row["id"]),
        )
        return row["id"], False
    cur.execute(
        "INSERT INTO execucao (questao_id, modelo_id, fase, numero_execucao, "
        "temperatura, semente, status, iniciada_em) "
        "VALUES (%s,%s,%s,%s,%s,%s,'pendente', now()) RETURNING id",
        (questao_id, modelo_id, fase, numero, temperatura, semente),
    )
    return cur.fetchone()["id"], False


def par_concluido(cur, *, questao_id: int, modelo_id: int, fase: str,
                  execucoes: int) -> bool:
    """True se as execuções 1..N do par (questão, modelo) estão concluídas. Senão,
    reabre o par inteiro: o ASR compara execuções consecutivas (ADR-007), então um
    par interrompido não é completado depois, é refeito do zero."""
    filtro = ("questao_id=%s AND modelo_id=%s AND fase=%s AND numero_execucao <= %s")
    params = (questao_id, modelo_id, fase, execucoes)
    cur.execute(f"SELECT count(*) AS n FROM execucao WHERE {filtro} AND status='concluida'",
                params)
    if cur.fetchone()["n"] >= execucoes:
        return True
    cur.execute(f"DELETE FROM resposta WHERE execucao_id IN "
                f"(SELECT id FROM execucao WHERE {filtro})", params)
    cur.execute(f"UPDATE execucao SET status='pendente', finalizada_em=NULL WHERE {filtro}",
                params)
    return False


def gravar_resposta(cur, exec_id: int, resp: RespostaLLM, letra: Optional[str],
                    cadeia: str, num_reaps: int) -> None:
    cur.execute(
        "INSERT INTO resposta (execucao_id, letra_escolhida, cadeia_raciocinio, "
        "resumo_raciocinio, texto_bruto, tokens_entrada, tokens_saida, logprob_escolhida, "
        "num_reapresentacoes, modelo_retornado, system_fingerprint, motivo_parada, "
        "respondida_em) "
        "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())",
        (exec_id, letra, cadeia or None, resp.resumo_raciocinio, resp.texto,
         resp.tokens_entrada, resp.tokens_saida, resp.logprob_escolhida, num_reaps,
         resp.modelo_retornado, resp.system_fingerprint, resp.motivo_parada),
    )
    cur.execute("UPDATE execucao SET status='concluida', finalizada_em=now() WHERE id=%s",
                (exec_id,))


# --- Chamada com reprompt ----------------------------------------------------


def responder_com_reprompt(provedor: ProvedorLLM, identificador_api: str,
                           mensagens: list[dict], *, temperatura: float,
                           pedir_logprobs: bool, max_reprompts: int,
                           parametros_extra: Optional[dict] = None,
                           max_tokens: Optional[int] = None,
                           ) -> tuple[RespostaLLM, Optional[str], str, int]:
    """Chama o provedor; se não vier letra válida, reapresenta até max_reprompts.
    Devolve (ultima_resposta, letra, cadeia, num_reapresentacoes)."""
    historico = list(mensagens)
    num_reaps = 0
    extra = {"max_tokens": max_tokens} if max_tokens else {}
    while True:
        resp = provedor.responder(RequisicaoLLM(
            identificador_api=identificador_api,
            mensagens=historico,
            temperatura=temperatura,
            pedir_logprobs=pedir_logprobs,
            parametros_extra=parametros_extra or {},
            **extra,
        ))
        letra, cadeia = extrair_letra(resp.texto)
        if letra is not None or num_reaps >= max_reprompts:
            return resp, letra, cadeia, num_reaps
        historico = historico + [
            {"role": "assistant", "content": resp.texto},
            {"role": "user", "content": INSTRUCAO_REPROMPT},
        ]
        num_reaps += 1


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(
        description="Submete o corpus às LLMs e grava as respostas (etapa 4).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--dsn", default=os.environ.get("DATABASE_URL", "dbname=enem_benchmark"),
                   help="conninfo/URL do Postgres (ou env DATABASE_URL)")
    p.add_argument("--prompt", type=Path, default=raiz / "prompts" / "zero_shot_cot.txt",
                   help="template do prompt (seções [SYSTEM]/[USER])")
    p.add_argument("--modelo", nargs="+", metavar="NOME|ID", default=None,
                   help="modelo(s) a rodar, por nome ou código (default: os principais)")
    p.add_argument("--listar-modelos", action="store_true",
                   help="lista os modelos do BD (e se cada um pode rodar) e sai")
    p.add_argument("--only", type=int, nargs="+", metavar="ANO", default=None,
                   help="restringe a estes anos")
    p.add_argument("--area", choices=["LC", "CH", "CN", "MT"], default=None,
                   help="restringe a uma área")
    p.add_argument("--execucoes", type=int, default=5, metavar="N",
                   help="execuções independentes por questão/modelo")
    p.add_argument("--fase", choices=["inicial", "reavaliacao"], default="inicial",
                   help="fase do desenho experimental")
    p.add_argument("--max-reprompts", type=int, default=2,
                   help="reapresentações se a resposta não trouxer letra válida")
    p.add_argument("--temperatura", type=float, default=None,
                   help="temperatura enviada à API (default: padrão da API, p/ capturar "
                        "variância entre as 5 execuções; informe 0 p/ fixar determinístico)")
    p.add_argument("--semente", type=int, default=0,
                   help="semente da ordem aleatória das chamadas entre modelos e questões; "
                        "a coleta leva semanas e uma mudança no serviço não deve se "
                        "concentrar em um modelo ou edição (ADR-007)")
    p.add_argument("--max-erros-seguidos", type=int, default=10, metavar="N",
                   help="interrompe o modelo após N erros seguidos — cobre saldo esgotado "
                        "que o provedor não sinaliza como erro definitivo (a Anthropic "
                        "devolve 400; outros, 429)")
    p.add_argument("--limit", type=int, default=None, metavar="N",
                   help="processa no máximo N questões (para testes)")
    p.add_argument("--dry-run", action="store_true",
                   help="provedor falso e SEM gravar no banco — testa o fluxo sem chave, custo nem efeito")
    return p.parse_args(argv)


def _listar_modelos(modelos: list[dict]) -> None:
    LOG.info("%-30s %-12s %-38s %s", "modelo", "provedor", "codigo", "rodável?")
    for m in modelos:
        motivo = motivo_indisponivel(m["provedor"])
        estado = "sim" if motivo is None else f"não — {motivo}"
        LOG.info("%-30s %-12s %-38s %s", m["nome"], m["provedor"], m["codigo"], estado)


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    sistema_tpl, usuario_tpl = carregar_template(args.prompt)

    with psycopg.connect(args.dsn, row_factory=dict_row) as conn:
        conn.autocommit = True  # checkpoint por execução; transações explícitas onde precisa atomicidade
        with conn.cursor() as cur:
            if cur.execute("SELECT to_regclass('public.modelo')").fetchone()["to_regclass"] is None:
                LOG.error("schema não aplicado — rode carregar_bd.py --recriar-schema")
                return 2

            try:
                modelos = selecionar_modelos(cur, args.modelo)
            except ValueError as e:
                LOG.error("%s", e)
                return 2

            if args.listar_modelos:
                if args.modelo is None:
                    cur.execute("SELECT codigo FROM modelo")
                    modelos = selecionar_modelos(cur, [r["codigo"] for r in cur.fetchall()])
                _listar_modelos(modelos)
                return 0

            explicito = args.modelo is not None
            corpus = carregar_corpus(cur, args.only, args.area, args.limit)
            if not corpus:
                LOG.error("nenhuma questão de corpus encontrada (filtros: only=%s area=%s)",
                          args.only, args.area)
                return 2
            LOG.info("corpus: %d questões | modelos: %d | execuções/questão: %d | semente: %d%s",
                     len(corpus), len(modelos), args.execucoes, args.semente,
                     "  [DRY-RUN]" if args.dry_run else "")

            houve_erro_fatal = False
            ativos: list[tuple[dict, ProvedorLLM]] = []
            for m in modelos:
                # Resolve o provedor: no dry-run usamos o falso p/ todo modelo;
                # senão, pulamos (com aviso) o que não pode rodar — a menos que
                # o modelo tenha sido pedido explicitamente, aí é erro claro.
                if args.dry_run:
                    provedor: ProvedorLLM = ProvedorFalso()
                else:
                    try:
                        provedor = obter_provedor(m["provedor"])
                    except ProvedorNaoDisponivel as e:
                        if explicito:
                            LOG.error("✗ %s: %s", m["nome"], e.motivo)
                            houve_erro_fatal = True
                        else:
                            LOG.warning("pulando %s — %s", m["nome"], e.motivo)
                        continue
                LOG.info("▶ %s (%s) via %s", m["nome"], m["identificador_api"], provedor.nome)
                ativos.append((m, provedor))

            # Um processo por (modelo, edição): dois processos com edições em comum
            # colidiriam nos mesmos pares; com --only disjuntos, um modelo pode ser
            # coletado em paralelo. O advisory lock é da sessão e cai com o processo.
            if not args.dry_run:
                anos = sorted({q["ano"] for q in corpus})
                livres = []
                for m, provedor in ativos:
                    chaves = [m["id"] * 10000 + ano for ano in anos]
                    obtidas = []
                    for chave in chaves:
                        cur.execute("SELECT pg_try_advisory_lock(%s, %s) AS ok",
                                    (TRAVA_COLETA, chave))
                        if not cur.fetchone()["ok"]:
                            break
                        obtidas.append(chave)
                    if len(obtidas) == len(chaves):
                        livres.append((m, provedor))
                        continue
                    for chave in obtidas:
                        cur.execute("SELECT pg_advisory_unlock(%s, %s)", (TRAVA_COLETA, chave))
                    LOG.warning("pulando %s — edição já sendo coletada por outro processo",
                                m["nome"])
                ativos = livres

            # Ordem aleatória entre modelos e questões: uma mudança no serviço durante
            # a coleta se espalha, em vez de cair inteira num modelo ou edição. As 5
            # execuções de cada par seguem juntas (medem variância de amostragem).
            tarefas = [(m, provedor, q) for m, provedor in ativos for q in corpus]
            random.Random(args.semente).shuffle(tarefas)

            conts: dict[int, Counter] = {m["id"]: Counter() for m, _ in ativos}
            interrompidos: dict[int, str] = {}  # modelo_id -> motivo da parada
            seguidos: Counter = Counter()        # modelo_id -> erros desde a última resposta
            for m, provedor, q in tarefas:
                if m["id"] in interrompidos:
                    continue
                cont = conts[m["id"]]
                mensagens = montar_mensagens(sistema_tpl, usuario_tpl, q, q["alternativas"])
                if not args.dry_run:
                    with conn.transaction():
                        completo = par_concluido(cur, questao_id=q["id"], modelo_id=m["id"],
                                                 fase=args.fase, execucoes=args.execucoes)
                    if completo:
                        cont["pulada"] += args.execucoes
                        continue
                for n in range(1, args.execucoes + 1):
                    if args.dry_run:
                        # dry-run NÃO grava no banco: só simula o fluxo (corpus
                        # -> prompt -> provedor falso -> parse) e conta. Assim não
                        # contamina o benchmark real via idempotência.
                        _, letra, _, _ = responder_com_reprompt(
                            provedor, m["identificador_api"], mensagens,
                            temperatura=args.temperatura,
                            pedir_logprobs=m["expoe_logprobs"],
                            max_reprompts=args.max_reprompts,
                            parametros_extra=m["parametros_api"],
                            max_tokens=m["max_tokens"])
                        cont["concluida"] += 1
                        if letra is None:
                            cont["sem_letra"] += 1
                        continue
                    with conn.transaction():
                        exec_id, _ = garantir_execucao(
                            cur, questao_id=q["id"], modelo_id=m["id"],
                            fase=args.fase, numero=n, temperatura=args.temperatura,
                            semente=args.semente)
                    try:
                        resp, letra, cadeia, reaps = responder_com_reprompt(
                            provedor, m["identificador_api"], mensagens,
                            temperatura=args.temperatura,
                            pedir_logprobs=m["expoe_logprobs"],
                            max_reprompts=args.max_reprompts,
                            parametros_extra=m["parametros_api"],
                            max_tokens=m["max_tokens"])
                    except ErroProvedor as e:
                        with conn.transaction():
                            cur.execute("UPDATE execucao SET status='erro', "
                                        "finalizada_em=now() WHERE id=%s", (exec_id,))
                        cont["erro"] += 1
                        seguidos[m["id"]] += 1
                        if isinstance(e, ErroDefinitivo):
                            interrompidos[m["id"]] = str(e)
                            LOG.error("✗ %s interrompido (erro definitivo): %s", m["nome"], e)
                            break
                        if seguidos[m["id"]] >= args.max_erros_seguidos:
                            interrompidos[m["id"]] = f"{seguidos[m['id']]} erros seguidos; último: {e}"
                            LOG.error("✗ %s interrompido (%d erros seguidos): %s",
                                      m["nome"], seguidos[m["id"]], e)
                            break
                        LOG.warning("  erro %s Q%s exec %d (par refeito na retomada): %s",
                                    m["nome"], q["numero"], n, e)
                        break
                    with conn.transaction():
                        gravar_resposta(cur, exec_id, resp, letra, cadeia, reaps)
                    seguidos[m["id"]] = 0
                    cont["concluida"] += 1
                    if letra is None:
                        cont["sem_letra"] += 1

            for m, _ in ativos:
                cont = conts[m["id"]]
                LOG.info("%s: %d concluídas (%d sem letra válida), %d puladas, %d erros%s",
                         m["nome"], cont["concluida"], cont["sem_letra"],
                         cont["pulada"], cont["erro"],
                         " — INTERROMPIDO" if m["id"] in interrompidos else "")
            if interrompidos:
                houve_erro_fatal = True
                LOG.error("modelos interrompidos; corrija e rode de novo "
                          "(a retomada continua de onde parou):")
                for m, _ in ativos:
                    if m["id"] in interrompidos:
                        LOG.error("  %s: %s", m["nome"], interrompidos[m["id"]])

    if houve_erro_fatal:
        return 2
    LOG.info("\n=== fim. Prévia de acurácia: "
             "SELECT modelo_id, AVG(acerto::int) FROM vw_resposta_avaliada GROUP BY 1; ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
