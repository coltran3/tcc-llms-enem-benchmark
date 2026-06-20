#!/usr/bin/env python3
"""
Download das provas e gabaritos do ENEM em PDF (fonte: INEP).

Etapa inicial da POC do benchmark de LLMs no ENEM: baixa os PDFs oficiais do
INEP que servirão de fonte para a extração das questões (tabelas `prova`,
`questao`, `gabarito` do schema).

Estrutura dos PDFs do INEP
--------------------------
Cada exame regular tem dois dias de aplicação; cada dia é um PDF cobrindo DUAS
áreas da Matriz de Referência. A ordem das áreas por dia MUDOU em 2017 (o exame
passou a ser aplicado em dois domingos):
    até 2016:  D1 (sábado)  = CH + CN ;            D2 (domingo) = LC + MT [+ Redação]
    2017+   :  D1 (domingo) = LC + CH [+ Redação]; D2 (domingo) = CN + MT
Ver `EPOCAS_DIA_AREAS` / `areas_do_dia()`.

Padronizamos o caderno AZUL nos dois dias: CD1 no dia 1 e CD7 no dia 2 (a cor
NÃO segue o mesmo número entre os dias). No D2 a numeração 5-8 mapeia para
CD5=amarelo, CD6=cinza, CD7=azul, CD8=verde (verificado nos cabeçalhos de 2015 e
2025); o azul é o CD7. Prova e gabarito têm de ser o MESMO caderno, senão as
respostas não batem (cadernos embaralham ordem e alternativas). A cor real de
cada arquivo é registrada no manifesto (`caderno_cor`) e entra no nome local;
para gabaritos antigos (override) a cor vem do nome do arquivo na própria URL.

Resolução de URL (fórmula + overrides)
--------------------------------------
A URL de cada arquivo é resolvida em cascata por `resolver_url()`:
    1. OVERRIDES — URL explícita cadastrada em overrides_urls.json
       (é onde vivem os arquivos sem fórmula: gabaritos <= 2019).
    2. FÓRMULA por época:
         ano >= 2020         -> base nova, PV e GB
         2014 <= ano <= 2019 -> base antiga, somente PV (prova)
    3. Caso nenhum resolva -> UrlNaoCadastrada (falha só daquele arquivo).

Assim `--years` é iterável: anos novos "se montam sozinhos" pela fórmula; anos
antigos exigem uma entrada no overrides_urls.json (uma vez por ano).

Uso
---
    python scripts/download_provas.py                  # anos da POC (2015, 2025)
    python scripts/download_provas.py --years 2023 2024
    python scripts/download_provas.py --kinds prova    # só provas
    python scripts/download_provas.py --overwrite      # re-baixa o que já existe
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from cores import CORES

LOG = logging.getLogger("download_provas")

# --- Constantes do domínio ENEM ---------------------------------------------

ANOS_POC = [2015, 2025]

# Caderno baixado por dia (numeração contínua: dia 1 = CD1-4, dia 2 = CD5-8).
# Padronizado em AZUL: CD1 no D1, CD7 no D2 (a cor não acompanha o número).
CADERNO_POR_DIA = {1: 1, 2: 7}

# Cor da capa por número de caderno, conferida nos cabeçalhos dos PDFs (2015 e
# 2025 concordam): CD1=azul; no D2 a faixa 5-8 é amarelo/cinza/azul/verde. O azul
# do D2 é o CD7 — assumir CD5=azul era o bug.
COR_POR_CADERNO = {1: "azul", 5: "amarelo", 6: "cinza", 7: "azul", 8: "verde"}

# CORES (importada de cores.py, compartilhada com parse_provas) — usada para
# extrair a cor de URLs de override, cujos nomes de arquivo a trazem (ex.:
# gabaritos <= 2019, CADERNO_7_AZUL_DOMINGO.pdf).
_COR_RE = re.compile("(" + "|".join(CORES) + ")", re.IGNORECASE)

# Áreas cobertas por (dia) conforme a época. A ordem mudou em 2017, quando o ENEM
# passou a ser aplicado em dois domingos. Lista ordenada por ano_min decrescente:
# usa-se o primeiro bloco cujo ano_min <= ano. Vide schema: tabela `area`.
EPOCAS_DIA_AREAS = (
    (2017, {1: ["LC", "CH"], 2: ["CN", "MT"]}),
    (2009, {1: ["CH", "CN"], 2: ["LC", "MT"]}),
)


def areas_do_dia(ano: int, dia: int) -> list[str]:
    """Áreas cobertas por (ano, dia), pela tabela de épocas (`EPOCAS_DIA_AREAS`)."""
    for ano_min, mapa in EPOCAS_DIA_AREAS:
        if ano >= ano_min:
            return mapa[dia]
    raise ValueError(f"sem mapeamento dia->área para o ano {ano}")


def cor_do_caderno(dia: int, url: str) -> str:
    """Cor real da capa do caderno do arquivo.

    Overrides (gabaritos antigos) trazem a cor no nome do arquivo da URL; quando
    a URL não a traz (fórmula), deriva-se do número do caderno baixado no dia
    (CD1 = azul, CD5 = amarelo).
    """
    m = _COR_RE.search(url.rsplit("/", 1)[-1])   # só o nome do arquivo, não o path
    if m:
        return m.group(1).lower()
    return COR_POR_CADERNO[CADERNO_POR_DIA[dia]]

# tipo lógico -> sigla usada nos nomes de arquivo do INEP
SIGLA = {"prova": "PV", "gabarito": "GB"}
TIPOS = list(SIGLA)
DIAS = (1, 2)

# --- Bases de URL no servidor download.inep.gov.br ---------------------------

# Única fonte aceita: todo PDF (fórmula ou override) tem de vir daqui. Documenta
# a intenção e impede que um override aponte acidentalmente para outra origem.
DOMINIO_PERMITIDO = "download.inep.gov.br"

BASE_NOVO = "https://download.inep.gov.br/enem/provas_e_gabaritos"
BASE_PROVAS_ANTIGO = "https://download.inep.gov.br/educacao_basica/enem/provas/{ano}"

# --- Validação de download ---------------------------------------------------

PDF_MAGIC = b"%PDF"
TAMANHO_MINIMO_BYTES = 50_000  # PDFs de prova têm vários MB; abaixo disso é erro/HTML
CHUNK = 64 * 1024


class UrlInvalida(Exception):
    """Falha ao resolver a URL de um arquivo — registrada por arquivo, não aborta o lote."""


class UrlNaoCadastrada(UrlInvalida):
    """A URL do arquivo não tem fórmula e não está nos overrides."""

    def __init__(self, ano: int, tipo: str, dia: int):
        super().__init__(
            f"URL não cadastrada para {ano}/{tipo}/d{dia}. "
            f"Adicione a URL em overrides_urls.json e rode de novo."
        )


class OverrideForaDoDominio(UrlInvalida):
    """Override aponta para um host fora de DOMINIO_PERMITIDO."""

    def __init__(self, ano: int, tipo: str, dia: int, host: str):
        super().__init__(
            f"override de {ano}/{tipo}/d{dia} aponta para host não permitido "
            f"({host!r}); só {DOMINIO_PERMITIDO} é aceito."
        )


@dataclass(frozen=True)
class Arquivo:
    """Um PDF a baixar: prova ou gabarito de um dia de uma edição."""

    ano: int
    tipo: str  # 'prova' | 'gabarito'
    dia: int  # 1 | 2
    url: str
    caderno_cor: str  # cor REAL da capa; por fórmula é o azul padrão (CD1 no D1, CD7 no D2), mas um override pode trazer outra cor (vide cor_do_caderno)

    @property
    def nome_local(self) -> str:
        return f"{self.ano}_{self.tipo}_d{self.dia}_{self.caderno_cor}.pdf"

    @property
    def caminho_relativo(self) -> str:
        return f"{self.ano}/{self.nome_local}"


# --- Resolução de URL --------------------------------------------------------


def _url_formula(ano: int, tipo: str, dia: int) -> Optional[str]:
    """URL derivada por fórmula, ou None se a época/tipo não tem fórmula."""
    cd = CADERNO_POR_DIA[dia]
    if ano >= 2020:
        return f"{BASE_NOVO}/{ano}_{SIGLA[tipo]}_impresso_D{dia}_CD{cd}.pdf"
    if tipo == "prova" and ano >= 2014:
        base = BASE_PROVAS_ANTIGO.format(ano=ano)
        return f"{base}/{ano}_PV_impresso_D{dia}_CD{cd}.pdf"
    return None


def resolver_url(ano: int, tipo: str, dia: int, overrides: dict) -> str:
    """Override explícito > fórmula da época > erro."""
    url = overrides.get(str(ano), {}).get(tipo, {}).get(str(dia))
    if url:
        host = urlparse(url).netloc.lower()
        if host != DOMINIO_PERMITIDO:
            raise OverrideForaDoDominio(ano, tipo, dia, host)
        return url
    url = _url_formula(ano, tipo, dia)
    if url:
        return url
    raise UrlNaoCadastrada(ano, tipo, dia)


def montar_arquivos(anos: list[int], tipos: list[str], overrides: dict) -> tuple[list[Arquivo], list[str]]:
    """Resolve todos os (ano, tipo, dia). Retorna (arquivos_ok, erros_de_url).

    Quando prova e gabarito do mesmo dia são pedidos, exige que tenham a MESMA
    cor de caderno: cadernos diferentes embaralham ordem e alternativas, então um
    gabarito de cor distinta da prova daria respostas trocadas. Um descasamento
    — típico de override mal cadastrado — vira erro e descarta o gabarito daquele
    dia, em vez de passar silencioso.
    """
    arquivos: list[Arquivo] = []
    erros: list[str] = []
    for ano in anos:
        por_dia: dict[int, dict[str, Arquivo]] = {}
        for tipo in tipos:
            for dia in DIAS:
                try:
                    url = resolver_url(ano, tipo, dia, overrides)
                    cor = cor_do_caderno(dia, url)
                    por_dia.setdefault(dia, {})[tipo] = Arquivo(ano, tipo, dia, url, cor)
                except UrlInvalida as exc:
                    erros.append(str(exc))
        for dia, do_dia in por_dia.items():
            prova, gabarito = do_dia.get("prova"), do_dia.get("gabarito")
            if prova and gabarito and prova.caderno_cor != gabarito.caderno_cor:
                erros.append(
                    f"{ano}/d{dia}: cor do gabarito ({gabarito.caderno_cor}) difere "
                    f"da prova ({prova.caderno_cor}) — cadernos diferentes trocam as "
                    f"respostas. Corrija a URL em overrides_urls.json. Gabarito descartado."
                )
                del do_dia["gabarito"]
            arquivos.extend(do_dia.values())
    return arquivos, erros


# --- Download ----------------------------------------------------------------


def criar_sessao() -> requests.Session:
    sessao = requests.Session()
    retry = Retry(
        total=5,
        backoff_factor=1.0,
        status_forcelist=(429, 500, 502, 503, 504),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    sessao.mount("https://", adapter)
    sessao.mount("http://", adapter)
    sessao.headers.update(
        {"User-Agent": "tcc-enem-benchmark/0.1 (download de provas oficiais do INEP)"}
    )
    return sessao


def _hash_arquivo(caminho: Path) -> tuple[int, str]:
    sha = hashlib.sha256()
    total = 0
    with caminho.open("rb") as fh:
        for bloco in iter(lambda: fh.read(CHUNK), b""):
            sha.update(bloco)
            total += len(bloco)
    return total, sha.hexdigest()


def baixar(arquivo: Arquivo, destino: Path, sessao: requests.Session, timeout: int) -> tuple[int, str]:
    """Baixa para um .part e renomeia atomicamente. Retorna (bytes, sha256)."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    tmp = destino.with_suffix(destino.suffix + ".part")
    sha = hashlib.sha256()
    total = 0
    LOG.info("GET %s", arquivo.url)
    try:
        with sessao.get(arquivo.url, stream=True, timeout=timeout) as resp:
            resp.raise_for_status()
            ctype = resp.headers.get("Content-Type", "")
            if "pdf" not in ctype.lower():
                LOG.warning("  Content-Type inesperado: %r (validando pelos magic bytes)", ctype)
            primeiro = True
            with tmp.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=CHUNK):
                    if not chunk:
                        continue
                    if primeiro:
                        if not chunk.startswith(PDF_MAGIC):
                            raise ValueError("conteúdo não é PDF (magic bytes ausentes)")
                        primeiro = False
                    fh.write(chunk)
                    sha.update(chunk)
                    total += len(chunk)
        if total < TAMANHO_MINIMO_BYTES:
            raise ValueError(f"arquivo muito pequeno ({total} bytes), provável erro")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(destino)
    return total, sha.hexdigest()


# --- Manifesto ---------------------------------------------------------------


def carregar_overrides(caminho: Path) -> dict:
    if not caminho.exists():
        LOG.warning("overrides não encontrado em %s — seguindo só com fórmula", caminho)
        return {}
    with caminho.open(encoding="utf-8") as fh:
        return json.load(fh)


def carregar_manifesto(caminho: Path) -> dict:
    if not caminho.exists():
        return {}
    with caminho.open(encoding="utf-8") as fh:
        return json.load(fh)


def escrever_json_atomico(caminho: Path, dados: dict) -> None:
    """Grava num .tmp e renomeia — mesmo padrão atômico dos PDFs (.part + replace).

    O manifesto é o artefato de reprodutibilidade; uma interrupção no meio do
    json.dump não pode deixá-lo truncado.
    """
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_suffix(caminho.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(dados, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(caminho)


def entrada_manifesto(arquivo: Arquivo, tamanho: int, sha256: str) -> dict:
    return {
        "ano": arquivo.ano,
        "tipo": arquivo.tipo,
        "dia": arquivo.dia,
        "areas": areas_do_dia(arquivo.ano, arquivo.dia),
        "caderno_cor": arquivo.caderno_cor,
        "aplicacao": "regular",
        "url": arquivo.url,
        "arquivo": arquivo.caminho_relativo,
        "bytes": tamanho,
        "sha256": sha256,
        "baixado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent
    p = argparse.ArgumentParser(
        description="Baixa provas e gabaritos do ENEM em PDF (fonte: INEP).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--years", type=int, nargs="+", default=ANOS_POC, metavar="ANO",
                   help="anos a baixar")
    p.add_argument("--kinds", choices=TIPOS, nargs="+", default=TIPOS,
                   help="o que baixar")
    p.add_argument("--out", type=Path, default=raiz.parent / "data" / "raw",
                   help="diretório de saída")
    p.add_argument("--overrides", type=Path, default=raiz / "overrides_urls.json",
                   help="JSON com URLs explícitas (anos sem fórmula)")
    p.add_argument("--overwrite", action="store_true",
                   help="re-baixa mesmo que o arquivo já exista")
    p.add_argument("--timeout", type=int, default=60,
                   help="timeout de conexão/leitura por requisição (s)")
    return p.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    overrides = carregar_overrides(args.overrides)
    arquivos, erros_url = montar_arquivos(args.years, args.kinds, overrides)

    out: Path = args.out
    manifesto = carregar_manifesto(out / "manifest.json")
    sessao = criar_sessao()

    baixados = existentes = 0
    falhas: list[str] = list(erros_url)

    for arquivo in arquivos:
        destino = out / arquivo.caminho_relativo
        try:
            if destino.exists() and not args.overwrite:
                tamanho, sha256 = _hash_arquivo(destino)
                anterior = manifesto.get(arquivo.caminho_relativo, {}).get("sha256")
                if anterior and anterior != sha256:
                    raise ValueError(
                        f"sha256 local ({sha256[:12]}...) difere do manifesto "
                        f"({anterior[:12]}...); arquivo possivelmente corrompido. "
                        f"Use --overwrite para rebaixar."
                    )
                existentes += 1
                LOG.info("-- ja existe: %s", arquivo.caminho_relativo)
            else:
                tamanho, sha256 = baixar(arquivo, destino, sessao, args.timeout)
                baixados += 1
                LOG.info("OK %s (%.1f MB)", arquivo.caminho_relativo, tamanho / 1e6)
            manifesto[arquivo.caminho_relativo] = entrada_manifesto(arquivo, tamanho, sha256)
        except Exception as exc:  # noqa: BLE001 — registra e segue para os demais
            falhas.append(f"{arquivo.caminho_relativo}: {exc}")
            LOG.error("ERRO %s: %s", arquivo.caminho_relativo, exc)

    if baixados or existentes:
        escrever_json_atomico(out / "manifest.json", manifesto)

    LOG.info("\n— Resumo: %d baixado(s), %d já existia(m), %d falha(s) —",
             baixados, existentes, len(falhas))
    for f in falhas:
        LOG.info("  ERRO %s", f)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
