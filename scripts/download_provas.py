#!/usr/bin/env python3
"""
Etapa 1: baixa os PDFs oficiais do INEP (provas + gabaritos) e registra cada um
com sha256 num manifest.json versionado.

Fonte: o caderno acessível a deficientes visuais (texto adaptado, figuras trocadas
por "Descrição da ..."), um por dia. Prova e gabarito de um dia têm de ser do
mesmo caderno, senão as respostas não batem.

Resolução de URL em cascata (resolver_url): override explícito > fórmula da época
> erro. Decisões de design em docs/architecture.md (ADR-001, ADR-002, ADR-008).

Uso:
    python scripts/download_provas.py                  # recorte do corpus (2016–2025)
    python scripts/download_provas.py --years 2023 2024
    python scripts/download_provas.py --kinds prova    # só provas
    python scripts/download_provas.py --overwrite      # re-baixa o que já existe
"""
from __future__ import annotations

import argparse
import hashlib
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

# Diretório dos scripts no sys.path: imports-irmãos (cores, jsonio) de qualquer cwd ou via -m.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cores import CORES  # noqa: E402
from jsonio import escrever_json_atomico, ler_json  # noqa: E402

LOG = logging.getLogger("download_provas")

# --- Constantes do domínio ENEM ---------------------------------------------

ANOS_CORPUS = list(range(2016, 2026))


@dataclass(frozen=True)
class CadernoAcessivel:
    """Caderno acessível de uma época: nº por dia, cor da capa e sufixo do PDF de prova."""

    por_dia: dict
    cor: dict            # nº do caderno -> cor da capa
    sufixo_prova: str    # o gabarito nunca tem sufixo


# Ordenada por ano_min decrescente: usa-se o primeiro bloco cujo ano_min <= ano.
# 2016: "Ledor" Branco/Cinza (pré-laranja). 2017+: Laranja "Braile e Ledor".
# 2025: o CD9/CD11 perdeu as descrições; o texto adaptado está só no PDF "_ledor".
EPOCAS_CADERNO = (
    (2025, CadernoAcessivel({1: 9, 2: 11}, {9: "laranja", 11: "laranja"}, "_ledor")),
    (2017, CadernoAcessivel({1: 9, 2: 11}, {9: "laranja", 11: "laranja"}, "")),
    (2016, CadernoAcessivel({1: 3, 2: 6}, {3: "branco", 6: "cinza"}, "_ledor")),
)


def caderno_acessivel(ano: int) -> CadernoAcessivel:
    for ano_min, cad in EPOCAS_CADERNO:
        if ano >= ano_min:
            return cad
    raise ValueError(f"sem caderno acessível mapeado para {ano} (recorte: 2016+)")

# Regex p/ extrair a cor do nome de arquivo em URLs de override (gabaritos <=2019).
_COR_RE = re.compile("(" + "|".join(CORES) + ")", re.IGNORECASE)

# Áreas por dia conforme a época (a ordem mudou em 2017). Ordenada por ano_min
# decrescente: usa-se o primeiro bloco cujo ano_min <= ano.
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


def cor_do_caderno(ano: int, dia: int, url: str) -> str:
    """Cor real da capa: do nome do arquivo na URL (overrides) ou, se ausente,
    derivada do caderno acessível do dia na época (EPOCAS_CADERNO)."""
    m = _COR_RE.search(url.rsplit("/", 1)[-1])   # só o nome do arquivo, não o path
    if m:
        return m.group(1).lower()
    cad = caderno_acessivel(ano)
    return cad.cor[cad.por_dia[dia]]

# tipo lógico -> sigla usada nos nomes de arquivo do INEP
SIGLA = {"prova": "PV", "gabarito": "GB"}
TIPOS = list(SIGLA)
DIAS = (1, 2)

# --- Bases de URL no servidor download.inep.gov.br ---------------------------

# Allowlist: todo PDF tem de vir daqui (impede override apontar para outra origem).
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
    caderno_cor: str  # cor real da capa (azul por fórmula; override pode trazer outra)

    @property
    def nome_local(self) -> str:
        return f"{self.ano}_{self.tipo}_d{self.dia}_{self.caderno_cor}.pdf"

    @property
    def caminho_relativo(self) -> str:
        return f"{self.ano}/{self.nome_local}"


# --- Resolução de URL --------------------------------------------------------


def _url_formula(ano: int, tipo: str, dia: int) -> Optional[str]:
    """URL derivada por fórmula, ou None se a época/tipo não tem fórmula
    (gabaritos <= 2019 têm nomes irregulares: vão nos overrides)."""
    cad = caderno_acessivel(ano)
    cd = cad.por_dia[dia]
    sufixo = cad.sufixo_prova if tipo == "prova" else ""
    if ano >= 2020:
        return f"{BASE_NOVO}/{ano}_{SIGLA[tipo]}_impresso_D{dia}_CD{cd}{sufixo}.pdf"
    if tipo == "prova":
        base = BASE_PROVAS_ANTIGO.format(ano=ano)
        return f"{base}/{ano}_PV_impresso_D{dia}_CD{cd}{sufixo}.pdf"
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

    Exige que prova e gabarito do mesmo dia tenham a MESMA cor de caderno (cores
    diferentes embaralham ordem/alternativas); um descasamento vira erro e
    descarta o gabarito daquele dia, em vez de passar silencioso.
    """
    arquivos: list[Arquivo] = []
    erros: list[str] = []
    for ano in anos:
        por_dia: dict[int, dict[str, Arquivo]] = {}
        for tipo in tipos:
            for dia in DIAS:
                try:
                    url = resolver_url(ano, tipo, dia, overrides)
                    cor = cor_do_caderno(ano, dia, url)
                    por_dia.setdefault(dia, {})[tipo] = Arquivo(ano, tipo, dia, url, cor)
                except (UrlInvalida, ValueError) as exc:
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
    return ler_json(caminho)


def carregar_manifesto(caminho: Path) -> dict:
    return ler_json(caminho, default={})


def _agora() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def entrada_manifesto(arquivo: Arquivo, tamanho: int, sha256: str,
                      baixado_em: Optional[str] = None) -> dict:
    """``baixado_em`` vazio vira o instante atual; passe o anterior para preservá-lo."""
    return {
        "ano": arquivo.ano,
        "tipo": arquivo.tipo,
        "dia": arquivo.dia,
        "areas": areas_do_dia(arquivo.ano, arquivo.dia),
        "caderno": caderno_acessivel(arquivo.ano).por_dia[arquivo.dia],
        "caderno_cor": arquivo.caderno_cor,
        "aplicacao": "regular",
        "url": arquivo.url,
        "arquivo": arquivo.caminho_relativo,
        "bytes": tamanho,
        "sha256": sha256,
        "baixado_em": baixado_em or _agora(),
    }


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent
    p = argparse.ArgumentParser(
        description="Baixa provas e gabaritos do ENEM em PDF (fonte: INEP).",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--years", type=int, nargs="+", default=ANOS_CORPUS, metavar="ANO",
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
        baixado_em = None  # None = agora; só se preserva se o arquivo não foi rebaixado
        try:
            if destino.exists() and not args.overwrite:
                tamanho, sha256 = _hash_arquivo(destino)
                entrada_anterior = manifesto.get(arquivo.caminho_relativo, {})
                anterior = entrada_anterior.get("sha256")
                if anterior == sha256:
                    # Mesmo conteúdo: manter a data do download real evita diff falso no manifesto.
                    baixado_em = entrada_anterior.get("baixado_em")
                elif anterior:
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
            manifesto[arquivo.caminho_relativo] = entrada_manifesto(
                arquivo, tamanho, sha256, baixado_em)
        except Exception as exc:  # noqa: BLE001 — registra e segue para os demais
            falhas.append(f"{arquivo.caminho_relativo}: {exc}")
            LOG.error("ERRO %s: %s", arquivo.caminho_relativo, exc)

    if baixados or existentes:
        # sort_keys: o manifesto é versionado; ordem estável evita diffs espúrios.
        escrever_json_atomico(out / "manifest.json", manifesto, sort_keys=True)

    LOG.info("\n— Resumo: %d baixado(s), %d já existia(m), %d falha(s) —",
             baixados, existentes, len(falhas))
    for f in falhas:
        LOG.info("  ERRO %s", f)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
