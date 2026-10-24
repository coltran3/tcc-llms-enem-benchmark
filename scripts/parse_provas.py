#!/usr/bin/env python3
"""
Etapa 2 da POC: extrai questões (enunciado, alternativas A–E, gabarito) dos PDFs.

Este módulo é uma BIBLIOTECA: ``processar_grupo``/``gerar_saidas`` devolvem as
questões em memória (um dict por edição × área) e ``carregar_bd.py`` as consome
direto — não há JSON intermediário em disco. O CLI só parseia e reporta;
``--dump-json DIR`` grava os dicts apenas para depuração.

Princípios (detalhes em docs/architecture.md, ADR-003):
  * EXTRAÇÃO fiel (todas as questões) × SELEÇÃO de corpus (flag reversível
    incluida_corpus/motivo_exclusao): exclui figura sem descrição, língua não
    escolhida, anuladas e extração incompleta — sem descartar o registro.
  * Área, faixa de numeração e língua vêm do CABEÇALHO do PDF, não do manifesto
    (que fixa dia->área pelo layout pós-2017, incorreto para edições antigas).

Estrutura dos PDFs (verificada em 2015 e 2025): prova em 2 colunas ou, página a
página, em coluna única (ver Leiaute), marcador
"Questão NN"; gabarito linear "nº/letra" (LE traz inglês+espanhol por número).

Uso:
    python scripts/parse_provas.py                 # parseia tudo e reporta stats
    python scripts/parse_provas.py --lingua espanhol
    python scripts/parse_provas.py --only 2025     # só um ano
    python scripts/parse_provas.py --dump-json /tmp/dbg   # (debug) cospe os JSON
    # gravar no banco:  python scripts/carregar_bd.py
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import logging
import os
import re
import statistics
import sys
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Iterable, Optional

import fitz  # PyMuPDF

# Diretório dos scripts no sys.path: imports-irmãos (cores, jsonio) de qualquer cwd ou via -m.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cores import CORES  # noqa: E402
from jsonio import escrever_json_atomico, ler_json  # noqa: E402

LOG = logging.getLogger("parse_provas")

# --- Constantes do domínio ---------------------------------------------------

COLUNA_DIVISOR_FRAC = 0.5      # fração da largura que separa as 2 colunas
# Página de coluna única: alguma linha atravessa o divisor com folga dos dois lados.
# Em página de 2 colunas nenhuma atravessa; layout misto só existe na redação.
FOLGA_DIVISOR = 20.0           # pt de cada lado do divisor
TOL_FAIXA = 4.0                # pt — fronteiras mais próximas que isto abrem uma faixa só
# Linha da metade direita com ao menos isto de caracteres é prosa (TEXTO I | TEXTO II,
# alternativas lado a lado), não rótulo de figura.
PROSA_MIN = 40
BANDA_TOPO = 115.0            # y abaixo disto é cabeçalho (logo/título/barcode)
BANDA_RODAPE = 742.0         # y acima disto é rodapé (numeração/área corrente)
BANDA_TOPO_NUMERO = 70.0     # número isolado acima disto é ruído; a questão pode começar em y≈77
# Limiares de detecção de FIGURA (sem descrição, exclui a questão) vs. fórmula
# inline renderizada como imagem. 2025 codifica figuras como raster, 2015 como
# vetor — daí dois conjuntos de constantes. Calibração detalhada em
# docs/architecture.md (ADR-003).
IMG_FIG_ALTURA_MIN = 95.0    # pt — altura mínima para contar como figura raster
IMG_FIG_AREA_MIN = 10000.0   # pt² — área mínima para contar como figura raster
# "Alternativas em imagem": questão sem 5 alternativas textuais E com figura na
# região. Limiar próprio (imagem de alternativa é menor que figura de enunciado),
# seguro porque o guard das "5 alternativas" preserva questões íntegras.
IMG_ALT_AREA_MIN = 3000.0    # pt² — área mínima p/ contar como imagem de alternativa
IMG_ALT_QTD_MIN = 3          # nº mínimo de imagens p/ "alternativas em imagem"
# Figura vetorial: ao menos um traço grande (caixa/contorno) e muitos segmentos;
# ruído (grades, barras de fração) tem só traços minúsculos.
VEC_SEG_AREA_MIN = 50.0      # pt² — ignora segmentos/pontos triviais
VEC_FIG_MAIOR_MIN = 6000.0   # pt² — maior traço da região p/ contar como figura
VEC_FIG_SEG_MIN = 8          # nº mínimo de segmentos não-triviais na região
LETRAS = ("A", "B", "C", "D", "E")
LINGUAS = {"ingles": "inglês", "espanhol": "espanhol"}

# Substrings canônicas (sem acento, maiúsculas) -> código de área.
AREA_SUBSTRINGS = [
    ("LINGUAGENS", "LC"),
    ("CIENCIAS HUMANAS", "CH"),
    ("CIENCIAS DA NATUREZA", "CN"),
    ("MATEMATICA", "MT"),
]
AREA_NOME = {
    "LC": "Linguagens, Códigos e suas Tecnologias",
    "CH": "Ciências Humanas e suas Tecnologias",
    "CN": "Ciências da Natureza e suas Tecnologias",
    "MT": "Matemática e suas Tecnologias",
}

MARCADOR_RE = re.compile(r"(?i)\bquest[ãa]o\s+(\d{1,3})\b")
# Fonte da letra da alternativa (letra no círculo) em 2016–2025.
FONTE_ALT = "BundesbahnPi"
ALT_PREFIXO_RE = re.compile(r"^\s*[A-E]\s*")

# 2021: glifos Arial nomeados pelo ID TrueType ("/g70") sem entrada no ToUnicode.
# ID -> caractere na ordem de glifos do ArialMT/Arial-BoldMT (só IDs presentes nos PDFs).
FONTES_GID_ARIAL = ("ArialMT", "Arial-BoldMT")
ARIAL_GID = {
    **{19 + i: c for i, c in enumerate("0123456789")},
    **{36 + i: chr(ord("A") + i) for i in range(26)},
    **{68 + i: chr(ord("a") + i) for i in range(26)},
    3: " ", 4: "!", 5: '"', 6: "#", 8: "%", 11: "(", 12: ")", 13: "*", 15: ",",
    16: "-", 17: ".", 18: "/", 29: ":", 30: ";", 32: "=", 34: "?", 62: "[",
    64: "]", 95: "|", 100: "Ç", 101: "É", 105: "á", 106: "à", 107: "â",
    109: "ã", 111: "ç", 112: "é", 114: "ê", 116: "í", 120: "ñ", 121: "ó",
    123: "ô", 124: "ö", 125: "õ", 126: "ú", 131: "°", 148: "≤", 149: "≥",
    157: "ª", 162: "¿", 163: "¡", 168: "∆", 171: "…", 173: "Ã", 174: "Õ",
    177: "–", 178: "—", 179: "“", 180: "”", 181: "‘", 182: "’", 191: "fi",
    192: "fl", 199: "Ê", 200: "Á", 237: "−", 307: "φ", 3032: "\u200a",
}
GID_NOME_RE = re.compile(r"^g(\d+)$")
RANGE_RE = re.compile(r"(?i)quest[õo]es\s+de\s+(\d{1,3})\s+a\s+(\d{1,3})")
# Cabeçalho de seção: a linha é SÓ o range (+ opcional "(opção …)"). Ancorado
# para não casar prosa de instrução ("ATENÇÃO: as questões de 91 a 95 são…").
HEADER_RANGE_RE = re.compile(
    r"(?i)^\s*quest[õo]es\s+de\s+\d{1,3}\s+a\s+\d{1,3}\s*(?:\(op[çc][ãa]o[^)]*\))?\s*$")
# Cabeçalho de TEXTO-BASE compartilhado ("Texto para as Questões de X a Y"): o
# texto que segue serve a todo o intervalo e é repetido em cada questão de [X,Y]
# para nenhuma ficar incompleta.
TEXTO_BASE_RE = re.compile(
    r"(?i)^\s*textos?\s+para\s+(?:as?\s+)?quest[õo]es\s+de\s+(\d{1,3})\s+a\s+(\d{1,3})\b")
OPCAO_RE = re.compile(r"(?i)\(op[çc][ãa]o:?\s+(ingl[êe]s|espanhol)\)")
COR_RE = re.compile(r"(?i)\b(" + "|".join(CORES) + r")\b")  # CORES compartilhada com download_provas
BARCODE_RE = re.compile(r"^\*[0-9A-Z]+\*$")
# Anulação em nota de rodapé ("* Questão 94 Anulada", 2020 D2): a célula da letra traz só "*".
ANULADA_NOTA_RE = re.compile(r"(?i)quest[ãa]o\s+(\d{1,3})\s+anulad[ao]")
# Título de área, inteiro ou quebrado em 2 linhas; sempre em caixa-alta.
AREA_TITULO_RE = re.compile(
    r"^(?:(?:LINGUAGENS, CÓDIGOS|CIÊNCIAS HUMANAS|CIÊNCIAS DA NATUREZA|MATEMÁTICA)"
    r"(?: E SUAS TECNOLOGIAS)?|E SUAS TECNOLOGIAS)(?: E REDAÇÃO)?$")
# Folha de rascunho da redação: encerra a última questão do 1º dia.
RASCUNHO_RE = re.compile(r"(?i)^(transcreva a sua reda[çc][ãa]o|rascunho$)")
# Início da proposta de redação (no D1, entre a LC 45 e a CH 46): encerra a questão aberta.
REDACAO_RE = re.compile(r"^(INSTRU[ÇC][ÕO]ES PARA A REDA[ÇC][ÃA]O|PROPOSTA DE REDA[ÇC][ÃA]O)")
WATERMARK_RE = re.compile(r"(?i)^(enem\s*\d{4}\s*){2,}")  # por prefixo: a marca d'água tem erros de digitação ("ENEN2025")
# Sinais de fórmula/símbolo que a extração de texto costuma corromper (CN/MT).
MATH_SIMBOLO_RE = re.compile(
    r"[λπΩμθαβγδΔΣσφψω√∑∫∂∇≤≥≠≈±∓×÷·∙∞°′″²³¹⁰⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉½¼¾→]")
ILEGIVEL_RE = re.compile(r"[\x00-\x08\x0b-\x1f\ufffd]")
# Bloco de descri\u00e7\u00e3o do caderno adaptado ("Descri\u00e7\u00e3o da figura:", "Descri\u00e7\u00e3o do
# gr\u00e1fico:"\u2026). Mai\u00fascula e dois-pontos o separam de prosa ("descri\u00e7\u00e3o do espa\u00e7o").
DESCRICAO_RE = re.compile(r"\bDescri[\u00e7c][\u00e3a]o d[aoe]s? [^:.;]{1,60}:")
MOTIVO_FIGURA = "figura sem descri\u00e7\u00e3o"
# Caixa da descri\u00e7\u00e3o: ret\u00e2ngulo preenchido de cinza neutro (fill \u2248 0,85).
CAIXA_CINZA = (0.7, 0.97)
CAIXA_ALTURA_MIN = 15.0      # pt \u2014 abaixo disto \u00e9 grifo de palavra, n\u00e3o caixa
# R\u00f3tulos de figura ap\u00f3s a descri\u00e7\u00e3o: a sequ\u00eancia de linhas curtas termina em
# conte\u00fado da quest\u00e3o (cabe\u00e7alho de texto, refer\u00eancia bibliogr\u00e1fica).
TEXTO_N_RE = re.compile(r"(?i)^texto\s+([ivx]+|\d+)$")
REFERENCIA_RE = re.compile(r"^(?:[A-Z\u00c0-\u00dd][A-Z\u00c0-\u00dd'\u2019 -]+, [A-Z\u00c0-\u00dd]\.|Dispon[\u00edi]vel em)")
# Palavras que s\u00f3 a frase tem: separam comando curto de r\u00f3tulo ("Pontos de amostragem").
PALAVRAS_FUNCIONAIS = frozenset(
    "a o as os ao aos \u00e0 \u00e0s um uma da do das dos em no na nos nas que \u00e9 s\u00e3o foi "
    "se por pelo pela para com esse essa este esta tem".split())

# Limiar de enunciado curto: abaixo disto a questão provavelmente depende de um
# texto-base compartilhado que não se repete no PDF (referencia "esse texto").
ENUNCIADO_CURTO = 130


# --- Estruturas --------------------------------------------------------------


@dataclass
class Linha:
    pagina: int
    coluna: int          # 0 = esquerda, 1 = direita
    x0: float
    y0: float
    y1: float
    texto: str
    alt: Optional[str] = None   # letra, se a linha abre uma alternativa
    faixa: float = 0.0          # y de início da faixa (coluna única); 0 em página de 2 colunas
    na_caixa: bool = False      # dentro de caixa de fundo cinza (bloco de descrição)

    @property
    def ordem(self) -> tuple:
        """Chave de ordenação na ordem de leitura (página, faixa, coluna, y)."""
        return (self.pagina, self.faixa, self.coluna, self.y0)


@dataclass
class Questao:
    numero: int
    lingua: Optional[str]            # 'ingles' | 'espanhol' | None
    enunciado: str
    alternativas: dict              # {'A': '...', ..., 'E': '...'}
    area_codigo: str
    paginas: list                   # páginas (1-based) que o item ocupa
    tem_imagem: bool = False
    depende_descricao: bool = False  # texto traz descrição de elemento visual
    anulada: bool = False
    letra_correta: Optional[str] = None
    fonte_gabarito: Optional[str] = None      # None = gabarito em PDF da prova
    motivo_sem_gabarito: Optional[str] = None  # sem gabarito oficial (revisoes_gabarito.json)
    incluida_corpus: bool = True
    motivo_exclusao: Optional[str] = None
    revisar_manual: bool = False    # no corpus, mas com qualidade a conferir
    motivo_revisao: Optional[str] = None
    # interno (não serializado): regiões para casar imagens
    _ordem_inicio: tuple = field(default=None, repr=False)
    _ordem_fim: tuple = field(default=None, repr=False)  # fim explícito (redação/rascunho)

    def chave(self) -> tuple:
        return (self.numero, self.lingua or "")


# --- Leitura e ordenação das linhas -----------------------------------------


def _normalizar(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.upper().strip()


def _coluna(x0: float, largura: float) -> int:
    """Coluna pela BORDA ESQUERDA (não pelo centro): linhas de largura cheia e
    elementos centralizados ficam na esquerda; só o que começa após o divisor vai
    para a direita. Classificar pelo centro embaralharia a ordem de leitura."""
    return 0 if x0 < largura * COLUNA_DIVISOR_FRAC else 1


@dataclass
class Leiaute:
    """Ordem de leitura de uma página. Sem faixas = 2 colunas (esquerda, depois
    direita). Coluna única = faixas verticais, cada uma lida por coluna quando a
    metade direita traz prosa, senão por y (rótulos de figura ficam no lugar)."""
    largura: float
    faixas: list = field(default_factory=list)   # [(y_inicio, por_coluna)] crescente

    def posicao(self, x0: float, y: float) -> tuple:
        """(faixa, coluna) de leitura do ponto."""
        coluna = _coluna(x0, self.largura)
        if not self.faixas:
            return 0.0, coluna
        inicio, por_coluna = next((f for f in reversed(self.faixas) if f[0] <= y),
                                  self.faixas[0])
        return inicio, coluna if por_coluna else 0


def leiaute_pagina(brutas: list, largura: float) -> Leiaute:
    """Leiaute a partir das linhas de conteúdo da página, (x0, y0, x1, texto, alt).

    Abrem faixa a linha que atravessa o divisor e o marcador de questão. Grade de
    alternativas (A–C à esquerda, D–E à direita, letra centrada na caixa) fica numa
    faixa só, lida por coluna."""
    meio = largura * COLUNA_DIVISOR_FRAC

    def atravessa(x0, x1):
        return x0 < meio - FOLGA_DIVISOR and x1 > meio + FOLGA_DIVISOR

    corpo = [b for b in brutas if BANDA_TOPO <= b[1] <= BANDA_RODAPE]
    if not any(atravessa(x0, x1) for x0, _, x1, _, _ in corpo):
        return Leiaute(largura)
    inicios = [0.0]
    for x0, y0, x1, texto, alt in sorted(brutas, key=lambda b: b[1]):
        if (atravessa(x0, x1) or MARCADOR_RE.match(texto.strip())) \
                and y0 - inicios[-1] > TOL_FAIXA:
            inicios.append(y0)
    faixas = []
    for i, inicio in enumerate(inicios):
        fim = inicios[i + 1] if i + 1 < len(inicios) else float("inf")
        direita = [b for b in brutas if inicio <= b[1] < fim and b[0] >= meio]
        prosa = any(len(b[3].strip()) >= PROSA_MIN or b[4] for b in direita)
        faixas.append((inicio, prosa))
    return Leiaute(largura, faixas)


def _motivo_ruido(texto: str, y0: float, pagina: Optional[int] = None) -> Optional[str]:
    """Regra que classifica a linha como cabeçalho/rodapé, ou None se for conteúdo.

    O nome da regra alimenta a auditoria de descartes (scripts/auditar_ruido.py)."""
    t = texto.strip()
    if not t:
        return "vazia"
    if BARCODE_RE.match(t):
        return "barcode"
    if WATERMARK_RE.match(t):
        return "watermark"
    # rodapé institucional: "ÁREA ... | Nº DIA | CADERNO N | COR" ("|" ou "•");
    # exige o formato completo: lista com "•" e "por dia" é conteúdo de questão
    if (("|" in t or "•" in t) and re.search(r"(?i)\d\s*[ºo°]\s*dia\b", t)
            and re.search(r"(?i)caderno\s*\d", t)):
        return "rodape_institucional"
    if AREA_TITULO_RE.match(t):
        return "titulo_area"
    # número isolado (página, ano, código da contracapa) nas bandas
    if re.fullmatch(r"\d{1,4}", t) and (y0 < BANDA_TOPO_NUMERO or y0 > BANDA_RODAPE):
        return "numero_banda"
    # nº da página logo acima da banda de rodapé (2023)
    if pagina is not None and t == str(pagina) and y0 > BANDA_RODAPE - 10:
        return "num_pagina_pre_rodape"
    return None


def _eh_ruido(texto: str, y0: float, pagina: Optional[int] = None) -> bool:
    """Linhas de cabeçalho/rodapé que não fazem parte de nenhuma questão."""
    return _motivo_ruido(texto, y0, pagina) is not None


def _ler_tounicode(cmap: str) -> dict:
    """código -> texto das seções bfchar/bfrange de um CMap ToUnicode."""
    def u(h: str) -> str:
        return bytes.fromhex(h).decode("utf-16-be", errors="replace")
    mapa: dict = {}
    for sec in re.findall(r"beginbfchar(.*?)endbfchar", cmap, re.S):
        for src, dst in re.findall(r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]*)>", sec):
            mapa[int(src, 16)] = u(dst)
    for sec in re.findall(r"beginbfrange(.*?)endbfrange", cmap, re.S):
        for lo, hi, dst in re.findall(
                r"<([0-9a-fA-F]+)>\s*<([0-9a-fA-F]+)>\s*(<[0-9a-fA-F]*>|\[[^\]]*\])", sec):
            lo, hi = int(lo, 16), int(hi, 16)
            if dst.startswith("["):
                for k, d in enumerate(re.findall(r"<([0-9a-fA-F]*)>", dst)):
                    mapa[lo + k] = u(d)
            else:
                base = int(dst[1:-1], 16)
                for k in range(hi - lo + 1):
                    mapa[lo + k] = chr(base + k)
    return mapa


def reparar_tounicode(doc: fitz.Document) -> int:
    """Completa o ToUnicode das fontes em FONTES_GID_ARIAL via /Differences +
    ARIAL_GID, só no documento aberto (o arquivo não muda). Devolve nº de fontes."""
    reparadas = 0
    for xref in range(1, doc.xref_length()):
        if doc.xref_get_key(xref, "Type")[1] != "/Font":
            continue
        if doc.xref_get_key(xref, "BaseFont")[1].split("+")[-1] not in FONTES_GID_ARIAL:
            continue
        tipo_tu, ref_tu = doc.xref_get_key(xref, "ToUnicode")
        if tipo_tu != "xref":
            continue
        dif = doc.xref_get_key(xref, "Encoding/Differences")[1]
        gids: dict = {}
        codigo = 0
        for tok in re.findall(r"\d+|/[^\s/\[\]]+", dif):
            if tok.startswith("/"):
                m = GID_NOME_RE.match(tok[1:])
                if m:
                    gids[codigo] = ARIAL_GID.get(int(m.group(1)), "\ufffd")
                codigo += 1
            else:
                codigo = int(tok)
        if not gids:
            continue
        xref_tu = int(ref_tu.split()[0])
        mapa = _ler_tounicode(doc.xref_stream(xref_tu).decode("latin-1"))
        mapa.update(gids)
        entradas = "".join("<%02x> <%s>\n" % (c, t.encode("utf-16-be").hex())
                           for c, t in sorted(mapa.items()))
        cmap = ("/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n"
                "/CMapName /Reparado def /CMapType 2 def\n"
                "1 begincodespacerange <00> <ff> endcodespacerange\n"
                f"{len(mapa)} beginbfchar\n{entradas}endbfchar\n"
                "endcmap CMapName currentdict /CMap defineresource pop end end")
        doc.update_stream(xref_tu, cmap.encode("ascii"))
        reparadas += 1
    return reparadas


def _letra_alternativa(spans: list) -> Optional[str]:
    for sp in spans:
        if sp["text"].strip():
            letra = sp["text"].strip()
            return letra if FONTE_ALT in sp["font"] and letra in LETRAS else None
    return None


def _linhas_pagina(pg: fitz.Page) -> list:
    """[(x0, y0, x1, y1, texto, alt)] das linhas com texto, na ordem nativa."""
    brutas = []
    for bloco in pg.get_text("dict")["blocks"]:
        if bloco.get("type", 0) != 0:   # 0 = texto
            continue
        for ln in bloco["lines"]:
            texto = "".join(sp["text"] for sp in ln["spans"])
            if texto.strip():
                brutas.append((*ln["bbox"], texto, _letra_alternativa(ln["spans"])))
    return brutas


def _leiaute(brutas: list, largura: float, pagina: int) -> Leiaute:
    return leiaute_pagina([(x0, y0, x1, t, alt) for x0, y0, x1, _, t, alt in brutas
                           if not _eh_ruido(t, y0, pagina)], largura)


def _caixas_cinza(pg: fitz.Page) -> list:
    """Retângulos de fundo cinza neutro: a caixa da descrição no caderno adaptado."""
    caixas = []
    for d in pg.get_drawings():
        cor = d.get("fill")
        if (cor and "f" in d["type"] and d["rect"].height > CAIXA_ALTURA_MIN
                and max(cor) - min(cor) < 0.02 and CAIXA_CINZA[0] < cor[0] < CAIXA_CINZA[1]):
            caixas.append(d["rect"])
    return caixas


def extrair_linhas(doc: fitz.Document) -> list:
    """Todas as linhas de texto do PDF em ordem de leitura (ver Leiaute)."""
    reparar_tounicode(doc)
    linhas: list = []
    for pno in range(doc.page_count):
        pg = doc[pno]
        brutas = _linhas_pagina(pg)
        leiaute = _leiaute(brutas, pg.rect.width, pno + 1)
        caixas = _caixas_cinza(pg)
        for x0, y0, x1, y1, texto, alt in brutas:
            faixa, coluna = leiaute.posicao(x0, y0)
            ponto = fitz.Point(x0 + 8, (y0 + y1) / 2)
            linhas.append(Linha(pno + 1, coluna, x0, y0, y1, texto, alt, faixa,
                                any(c.contains(ponto) for c in caixas)))
    linhas.sort(key=lambda l: l.ordem)
    return linhas


# --- Faixas de área (derivadas do cabeçalho) --------------------------------


def _codigo_area(texto: str) -> Optional[str]:
    norm = _normalizar(texto)
    for sub, cod in AREA_SUBSTRINGS:
        if sub in norm:
            return cod
    return None


def detectar_faixas_area(linhas: list) -> tuple:
    """Mapeia faixas de numeração -> área e a faixa de Língua Estrangeira.

    Retorna (faixas, le_faixa) onde:
      faixas   = [(area_codigo, num_inicio, num_fim)]  (uma por área do dia)
      le_faixa = (inicio, fim) dos itens de LE, ou None.
    A faixa principal vem de "Questões de X a Y" (sem "opção"), associada ao
    nome de área mais próximo acima. A faixa de LE vem da linha com "(opção …)".
    """
    faixas: dict = {}            # codigo -> (lo, hi)
    le_faixa: Optional[tuple] = None
    for i, ln in enumerate(linhas):
        if not HEADER_RANGE_RE.match(ln.texto.strip()):
            continue
        m = RANGE_RE.search(ln.texto)
        lo, hi = int(m.group(1)), int(m.group(2))
        if OPCAO_RE.search(ln.texto):       # "Questões de X a Y (opção inglês)"
            le_faixa = (lo, hi) if le_faixa is None else le_faixa
            continue
        # faixa principal: procura nome de área nas linhas anteriores
        cod = None
        for j in range(i, max(-1, i - 6), -1):
            cod = _codigo_area(linhas[j].texto)
            if cod:
                break
        if cod:
            if cod in faixas:
                a, b = faixas[cod]
                faixas[cod] = (min(a, lo), max(b, hi))
            else:
                faixas[cod] = (lo, hi)
    ordenadas = sorted(((c, lo, hi) for c, (lo, hi) in faixas.items()),
                       key=lambda t: t[1])
    return ordenadas, le_faixa


def _area_do_numero(numero: int, faixas: list) -> Optional[str]:
    for cod, lo, hi in faixas:
        if lo <= numero <= hi:
            return cod
    return None


# --- Rótulos de figura após a descrição --------------------------------------


def _fecha_rotulos(ln: Linha) -> bool:
    """Linha que encerra a sequência de rótulos: conteúdo estrutural da questão."""
    t = ln.texto.strip()
    return bool(ln.alt or ln.na_caixa or MARCADOR_RE.match(t) or TEXTO_N_RE.match(t)
                or REFERENCIA_RE.match(t) or TEXTO_BASE_RE.match(t)
                or HEADER_RANGE_RE.match(t) or OPCAO_RE.search(t)
                or REDACAO_RE.match(t) or RASCUNHO_RE.match(t))


def _palavras(texto: str) -> list:
    return re.findall(r"[^\W\d_]+", texto)


def _corrida(texto: str) -> bool:
    """Linha de texto corrido: maioria das palavras em minúscula."""
    p = _palavras(texto)
    return bool(p) and sum(w[0].islower() for w in p) * 2 >= len(p)


def _frase(texto: str) -> bool:
    """Comando/título: começa em maiúscula, >= 4 palavras e alguma palavra funcional
    (rótulo é número, sigla, caixa-alta ou substantivo solto)."""
    p = _palavras(texto)
    return (texto[:1].isupper() and len(p) >= 4
            and any(w.lower() in PALAVRAS_FUNCIONAIS for w in p))


def descartar_rotulos(linhas: list, ao_descartar: Optional[Callable] = None) -> list:
    """Tira o texto interno de figura que segue a caixa da descrição (a descrição é
    o conteúdo acessível da figura).

    Após a última linha da caixa, descarta as linhas curtas até a primeira de prosa
    (>= PROSA_MIN) ou estrutural (_fecha_rotulos). Fica a frase final, se houver:
    linhas visuais (mesmo y) de texto corrido desde a que começa em maiúscula — o
    comando curto ou o título do texto seguinte, às vezes justificado palavra a
    palavra.

    ``ao_descartar(ln, "rotulo_figura", None, None)``, se dado, é chamado para cada
    linha descartada (mesmo contrato de ``segmentar``)."""
    fora: set = set()
    n = len(linhas)
    i = 0
    while i < n:
        ln = linhas[i]
        if not (ln.na_caixa and DESCRICAO_RE.search(ln.texto)):
            i += 1
            continue
        k = i + 1
        while k < n and (linhas[k].na_caixa or _eh_ruido(linhas[k].texto, linhas[k].y0, linhas[k].pagina)):
            k += 1
        pagina = linhas[k - 1].pagina   # rótulos ficam na página da caixa
        visuais: list = []           # [(texto, índices)] das linhas visuais descartáveis
        while k < n:
            l = linhas[k]
            if l.pagina != pagina:
                break
            if _eh_ruido(l.texto, l.y0, l.pagina):
                k += 1
                continue
            if _fecha_rotulos(l) or len(l.texto.strip()) >= PROSA_MIN:
                break
            fim = k + 1
            while (fim < n and linhas[fim].pagina == l.pagina and abs(linhas[fim].y0 - l.y0) < 2
                   and not _fecha_rotulos(linhas[fim])
                   and len(linhas[fim].texto.strip()) < PROSA_MIN):
                fim += 1
            visuais.append((" ".join(linhas[j].texto.strip() for j in range(k, fim)),
                            range(k, fim)))
            k = fim
        inicio = len(visuais)
        while inicio > 0 and _corrida(visuais[inicio - 1][0]):
            inicio -= 1
            if visuais[inicio][0][:1].isupper():
                if not _frase(" ".join(t for t, _ in visuais[inicio:])):
                    inicio = len(visuais)
                break
        else:
            inicio = len(visuais)
        fora.update(j for _, idx in visuais[:inicio] for j in idx)
        i = k
    if ao_descartar:
        for j in sorted(fora):
            ao_descartar(linhas[j], "rotulo_figura", None, None)
    return [ln for j, ln in enumerate(linhas) if j not in fora]


# --- Segmentação em questões -------------------------------------------------


def segmentar(linhas: list, faixas: list, le_faixa: Optional[tuple],
              ao_descartar: Optional[Callable] = None) -> list:
    """Quebra o fluxo de linhas em questões pelos marcadores "Questão NN".

    Aplica o contexto de língua ("(opção …)") só aos itens da faixa de LE; blocos
    de texto-base são capturados à parte e repetidos no enunciado de cada questão
    do intervalo (senão as que só trazem o comando ficariam incompletas).

    ``ao_descartar(ln, motivo, questao, texto_base)``, se dado, é chamado para cada
    linha descartada por conteúdo dentro de uma questão (``questao``) ou de um
    texto-base (``texto_base`` = intervalo (lo, hi)); só observa, não altera o parse.
    """
    questoes: list = []
    atual: Optional[Questao] = None
    corpo: list = []
    ctx_lingua: Optional[str] = None
    bases: dict = {}                 # (lo, hi) -> texto-base já limpo
    cap_base: Optional[tuple] = None  # intervalo do texto-base sendo capturado
    base_buf: list = []

    def fechar():
        nonlocal atual, corpo
        if atual is not None:
            enun, alts = _parse_corpo(corpo)
            atual.enunciado = enun
            atual.alternativas = alts
            atual.paginas = sorted({l.pagina for l in corpo}) or [atual._ordem_inicio[0]]
            questoes.append(atual)
        atual, corpo = None, []

    def em_le(n: int) -> bool:
        return le_faixa is not None and le_faixa[0] <= n <= le_faixa[1]

    for ln in linhas:
        op = OPCAO_RE.search(ln.texto)
        if op:
            chave = "ingles" if op.group(1).lower().startswith("ingl") else "espanhol"
            ctx_lingua = chave
            continue
        mb = TEXTO_BASE_RE.match(ln.texto.strip())
        if mb:                       # início de um bloco de texto-base
            fechar()                 # o texto-base não pertence à questão anterior
            cap_base = (int(mb.group(1)), int(mb.group(2)))
            base_buf = []
            continue
        m = MARCADOR_RE.match(ln.texto.strip())
        if m:
            numero = int(m.group(1))
            area = _area_do_numero(numero, faixas)
            if area is None:        # marcador fora das faixas conhecidas -> ignora
                continue
            if cap_base is not None:  # 1º item após o texto-base encerra a captura
                bases[cap_base] = _limpar(" ".join(base_buf))
                cap_base, base_buf = None, []
            fechar()
            lingua = ctx_lingua if em_le(numero) else None
            atual = Questao(numero=numero, lingua=lingua, enunciado="",
                            alternativas={}, area_codigo=area, paginas=[],
                            _ordem_inicio=ln.ordem)
            continue
        if cap_base is not None:     # acumulando o corpo do texto-base
            t = ln.texto.strip()
            # ruído ou número de linha na margem do texto
            motivo = _motivo_ruido(t, ln.y0, ln.pagina) or (
                "numero_texto_base" if re.fullmatch(r"\d{1,3}", t) else None)
            if motivo:
                if ao_descartar:
                    ao_descartar(ln, motivo, None, cap_base)
                continue
            base_buf.append(t)
            continue
        if atual is None:
            continue
        if RASCUNHO_RE.match(ln.texto.strip()) or REDACAO_RE.match(ln.texto.strip()):
            atual._ordem_fim = ln.ordem  # figuras da redação não são da questão
            fechar()
            continue
        motivo = _motivo_ruido(ln.texto, ln.y0, ln.pagina) or (
            "header_range" if HEADER_RANGE_RE.match(ln.texto.strip()) else None)
        if motivo:
            if ao_descartar:
                ao_descartar(ln, motivo, atual, None)
            continue
        corpo.append(ln)
    fechar()
    if cap_base is not None:         # texto-base sem questão seguinte (defensivo)
        bases[cap_base] = _limpar(" ".join(base_buf))
    for q in questoes:               # repete o texto-base em cada questão do intervalo
        base = next((t for (lo, hi), t in bases.items() if lo <= q.numero <= hi), None)
        if base:
            q.enunciado = f"{base}\n\n{q.enunciado}".strip() if q.enunciado else base
    return questoes


def _parse_corpo(corpo: list) -> tuple:
    """Separa enunciado das alternativas A–E numa lista de linhas da questão.
    Letra repetida (linha solta em 2022–2023) anexa ao texto da alternativa.
    Alternativa em bloco (ver _alternativa_em_bloco) devolve alternativas vazias."""
    if _alternativa_em_bloco(corpo):
        return _limpar(" ".join(ln.texto.strip() for ln in corpo)), {}
    enun_linhas: list = []
    alternativas: dict = {}
    atual_letra: Optional[str] = None
    em_alternativas = False
    for ln in corpo:
        if ln.alt and (ln.alt == "A" or em_alternativas):
            em_alternativas = True
            atual_letra = ln.alt
            resto = ALT_PREFIXO_RE.sub("", ln.texto, count=1).strip()
            alternativas[atual_letra] = f"{alternativas.get(atual_letra, '')} {resto}"
        elif em_alternativas and atual_letra:
            alternativas[atual_letra] += " " + ln.texto.strip()
        else:
            enun_linhas.append(ln.texto.strip())
    enun = _limpar(" ".join(enun_linhas))
    alternativas = {k: _limpar(v) for k, v in alternativas.items()}
    return enun, alternativas


def _alternativa_em_bloco(corpo: list) -> bool:
    """Letra solta, sem gêmea com texto, coberta por linha recuada que começa
    acima dela: o bloco é de uma alternativa-figura e a atribuição é ambígua."""
    com_texto = {ln.alt for ln in corpo
                 if ln.alt and ALT_PREFIXO_RE.sub("", ln.texto, count=1).strip()}
    for ln in corpo:
        if not ln.alt or ln.alt in com_texto:
            continue
        if any(o.alt is None and o.pagina == ln.pagina and o.coluna == ln.coluna
               and o.x0 > ln.x0 + 5 and o.y0 < ln.y0 < o.y1 for o in corpo):
            return True
    return False


def _limpar(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\t", " ")).strip()


# --- Figuras (raster + vetor) ------------------------------------------------


def _regioes(questoes: list) -> list:
    """[(questao, ordem_inicio, ordem_fim)] na ordem de leitura."""
    marks = sorted(questoes, key=lambda q: q._ordem_inicio)
    regs = []
    for i, q in enumerate(marks):
        if i + 1 < len(marks):
            fim = marks[i + 1]._ordem_inicio
        else:  # última: até o fim da coluna (2 colunas) ou da página (coluna única)
            pagina, faixa, coluna, _ = q._ordem_inicio
            fim = (pagina, 1e9) if faixa else (pagina, 0.0, coluna, 1e9)
        if q._ordem_fim is not None:  # redação/rascunho só encurta a região
            fim = min(fim, q._ordem_fim)
        regs.append((q, q._ordem_inicio, fim))
    return regs


def _questao_em(regs: list, pos: tuple):
    for q, ini, fim in regs:
        if ini <= pos < fim:
            return q
    return None


def _decorativo(r: fitz.Rect, W: float, H: float) -> bool:
    """Fundo de página ou faixa que vaza a borda (ex.: tarja lateral de 2024)."""
    return (r.width > 0.85 * W and r.height > 0.85 * H) or r.x0 < -5 or r.y0 < -5


def marcar_figuras(doc: fitz.Document, questoes: list) -> None:
    """Marca tem_imagem nas questões cuja região contém uma FIGURA, em raster
    (≈2025) e vetor (≈2015), atribuindo cada elemento à questão pela ordem de
    leitura (ver Leiaute). Dois casos:
      1. Figura no enunciado — raster alto/grande ou traço vetorial grande.
      2. Alternativas em imagem — questão sem 5 alternativas textuais com figura
         na região (limiar relaxado, seguro pelo guard das "5 alternativas").
    """
    if not questoes:
        return
    regs = _regioes(questoes)
    vec_maior: dict = defaultdict(float)          # maior traço por questão
    vec_qtd: dict = defaultdict(int)              # nº de segmentos por questão
    raster_alt: dict = defaultdict(int)           # imagens "de alternativa" por questão
    for pno in range(doc.page_count):
        pg = doc[pno]
        W, H = pg.rect.width, pg.rect.height
        pagina = pno + 1
        leiaute = _leiaute(_linhas_pagina(pg), W, pagina)

        def ordem(x0: float, y: float) -> tuple:
            return (pagina, *leiaute.posicao(x0, y), y)

        # --- raster ---
        vistos = set()
        for img in pg.get_images(full=True):
            xref = img[0]
            if xref in vistos:
                continue
            vistos.add(xref)
            for r in pg.get_image_rects(xref):
                if _decorativo(r, W, H):
                    continue
                yc = (r.y0 + r.y1) / 2
                if yc < BANDA_TOPO or yc > BANDA_RODAPE:
                    continue
                q = _questao_em(regs, ordem(r.x0, yc))
                if q is None:
                    continue
                area = r.width * r.height
                if r.height >= IMG_FIG_ALTURA_MIN and area >= IMG_FIG_AREA_MIN:
                    q.tem_imagem = True          # figura grande no enunciado
                elif area >= IMG_ALT_AREA_MIN:
                    raster_alt[id(q)] += 1       # imagem do tamanho de alternativa
        # --- vetor: maior traço e nº de segmentos por questão ---
        for d in pg.get_drawings():
            r = d["rect"]
            if r.width <= 0 or r.height <= 0 or _decorativo(r, W, H):
                continue
            area = r.width * r.height
            if area < VEC_SEG_AREA_MIN:
                continue
            yc = (r.y0 + r.y1) / 2
            if yc < BANDA_TOPO or yc > BANDA_RODAPE:
                continue
            q = _questao_em(regs, ordem(r.x0, yc))
            if q is not None:
                vec_qtd[id(q)] += 1
                vec_maior[id(q)] = max(vec_maior[id(q)], area)
    for q in questoes:
        # 1. figura vetorial grande no enunciado
        if vec_maior[id(q)] >= VEC_FIG_MAIOR_MIN and vec_qtd[id(q)] >= VEC_FIG_SEG_MIN:
            q.tem_imagem = True
        # 2. extração não rendeu 5 alternativas textuais E há figura na região
        if not q.tem_imagem and _n_alts_preenchidas(q) < 5:
            if (raster_alt[id(q)] >= IMG_ALT_QTD_MIN
                    or vec_maior[id(q)] >= VEC_FIG_MAIOR_MIN
                    or vec_qtd[id(q)] >= VEC_FIG_SEG_MIN):
                q.tem_imagem = True


# --- Gabarito ----------------------------------------------------------------


def parse_gabarito(doc: fitz.Document, le_faixa: Optional[tuple]) -> tuple:
    """(gab, anuladas) a partir do PDF de gabarito.

    gab: (numero, lingua) -> letra. Itens de LE (na le_faixa) trazem duas letras
    seguidas (inglês, espanhol); os demais, uma só. Questões anuladas aparecem
    como "Anulado(a)" no lugar da letra ou em nota de rodapé. Tokeniza e varre
    número + letras/anulado.
    """
    texto = "\n".join(doc[p].get_text("text") for p in range(doc.page_count))
    return _parse_gabarito_texto(texto, le_faixa)


def _parse_gabarito_texto(texto: str, le_faixa: Optional[tuple]) -> tuple:
    tokens = [t.strip() for t in texto.split("\n") if t.strip()]
    gab: dict = {}
    anuladas: set = {int(m.group(1)) for m in ANULADA_NOTA_RE.finditer(texto)}
    i = 0
    n = len(tokens)
    while i < n:
        tok = tokens[i]
        if re.fullmatch(r"\d{1,3}", tok):
            numero = int(tok)
            if i + 1 < n and _normalizar(tokens[i + 1]).startswith("ANULAD"):
                anuladas.add(numero)
                i += 2
                continue
            letras = []
            j = i + 1
            while j < n and re.fullmatch(r"[A-E]", tokens[j]):
                letras.append(tokens[j])
                j += 1
            if letras:
                dual = le_faixa and le_faixa[0] <= numero <= le_faixa[1]
                if dual and len(letras) >= 2:
                    gab[(numero, "ingles")] = letras[0]
                    gab[(numero, "espanhol")] = letras[1]
                    i = j
                    continue
                if dual:
                    LOG.warning("gabarito: questão %d de LE com %d letra(s), esperava 2 "
                                "(inglês/espanhol); registrada como resposta única",
                                numero, len(letras))
                gab[(numero, None)] = letras[0]
                i = i + 2
                continue
        i += 1
    return gab, anuladas


def validar_cobertura_gabarito(questoes: list, gab: dict) -> list:
    """Avisos de cobertura do gabarito × questões (não levanta). O parse de gabarito
    é posicional (tokeniza número→letra); descasamento sinaliza que ele derivou:
      * número no gabarito sem questão parseada (token espúrio);
      * questão sem resposta no gabarito e não anulada (resposta perdida).
    """
    avisos: list = []
    if not gab:
        return avisos
    nums_parseados = {q.numero for q in questoes}
    nums_gabarito = {numero for numero, _lingua in gab}
    estranhos = sorted(nums_gabarito - nums_parseados)
    if estranhos:
        avisos.append(f"gabarito traz resposta p/ {len(estranhos)} número(s) sem "
                      f"questão parseada (tokenização?): {estranhos}")
    sem_resposta = sorted({q.numero for q in questoes
                           if q.letra_correta is None and not q.anulada
                           and not getattr(q, "motivo_sem_gabarito", None)})
    if sem_resposta:
        avisos.append(f"{len(sem_resposta)} questão(ões) sem resposta no gabarito "
                      f"(nem anuladas): {sem_resposta}")
    return avisos


# --- Política de corpus ------------------------------------------------------


def _n_alts_preenchidas(q: Questao) -> int:
    """Quantas das alternativas A–E têm texto (não vazias)."""
    return sum(1 for L in LETRAS if q.alternativas.get(L, "").strip())


def marcar_descricoes(questoes: list) -> None:
    """Marca depende_descricao quando enunciado (com texto-base) ou alternativa
    traz um bloco "Descrição d…:", haja ou não figura detectada no PDF."""
    for q in questoes:
        q.depende_descricao = any(DESCRICAO_RE.search(t)
                                  for t in [q.enunciado, *q.alternativas.values()])


def aplicar_politica(questoes: list, lingua_corpus: str) -> None:
    """Figura entra no corpus só com descrição textual (mantida no enunciado)."""
    for q in questoes:
        if q.anulada:
            q.incluida_corpus = False
            q.motivo_exclusao = "anulada pelo INEP"
        elif q.motivo_sem_gabarito:
            q.incluida_corpus = False
            q.motivo_exclusao = q.motivo_sem_gabarito
        elif q.tem_imagem and not q.depende_descricao:
            q.incluida_corpus = False
            q.motivo_exclusao = MOTIVO_FIGURA
        elif q.lingua is not None and q.lingua != lingua_corpus:
            q.incluida_corpus = False
            q.motivo_exclusao = f"língua não selecionada ({LINGUAS.get(q.lingua, q.lingua)})"
        elif (preenchidas := _n_alts_preenchidas(q)) != 5:
            # alternativas faltando ou vazias = não textuais (imagem/fórmula)
            q.incluida_corpus = False
            q.motivo_exclusao = f"alternativas não textuais ou extração incompleta ({preenchidas}/5)"
        elif q.letra_correta is None:
            q.incluida_corpus = False
            q.motivo_exclusao = "sem resposta no gabarito"


def _fracao_achatada(s: str) -> bool:
    """Alternativa curta com espaço interno = fração/expoente achatado ("4 1" = 1/4).

    Exclui separador de milhar ("1 250" colapsa para 4+ dígitos = não é fração)."""
    return " " in s.strip() and bool(re.search(r"\d", s)) and len(re.sub(r"\s+", "", s)) <= 3


def _alternativa_desproporcional(alts: dict) -> bool:
    """Alguma alternativa > 3× a mediana das outras: texto de figura ou da questão
    seguinte vazado para o fim dela (tipicamente a E)."""
    for letra, texto in alts.items():
        outras = [len(t) for L, t in alts.items() if L != letra]
        if outras and len(texto) > 20 and len(texto) > 3 * statistics.median(outras):
            return True
    return False


def _sufixo_vazado(alts: dict) -> bool:
    """>= 3 alternativas com o mesmo sufixo que atravessa um fim de frase e não
    termina em pontuação: rótulos de eixo/figura colados em cada alternativa."""
    vs = list(alts.values())
    for i, a in enumerate(vs):
        for b in vs[i + 1:]:
            s = os.path.commonprefix([a[::-1], b[::-1]])[::-1]
            if (len(s) >= 15 and sum(v.endswith(s) for v in vs) >= 3
                    and not s.rstrip().endswith((".", "!", "?"))
                    and re.search(r"[.)]\s+\S", s)):
                return True
    return False


def marcar_revisao(questoes: list) -> None:
    """Sinaliza questões NO corpus cuja qualidade precisa de conferência humana:
    notação matemática possivelmente corrompida (CN/MT), enunciado curto
    (provável texto-base compartilhado ausente) e texto vazado nas alternativas.
    Não exclui — só marca."""
    for q in questoes:
        if not q.incluida_corpus:
            continue
        motivos = []
        if len(q.enunciado) < ENUNCIADO_CURTO:
            motivos.append("enunciado curto (texto-base compartilhado?)")
        if q.area_codigo in ("CN", "MT"):
            alts = list(q.alternativas.values())
            if (any(MATH_SIMBOLO_RE.search(a) for a in alts)
                    or any(_fracao_achatada(a) for a in alts)
                    or MATH_SIMBOLO_RE.search(q.enunciado)):
                motivos.append("notação matemática possivelmente corrompida")
        if any(ILEGIVEL_RE.search(t) for t in [q.enunciado, *q.alternativas.values()]):
            motivos.append("caracteres ilegíveis na extração")
        if _alternativa_desproporcional(q.alternativas):
            motivos.append("alternativa desproporcional (texto vazado?)")
        if _sufixo_vazado(q.alternativas):
            motivos.append("sufixo repetido nas alternativas (rótulo vazado?)")
        if motivos:
            q.revisar_manual = True
            q.motivo_revisao = "; ".join(motivos)


# --- Processamento por dia ---------------------------------------------------


@dataclass
class Grupo:
    ano: int
    dia: int
    aplicacao: str
    prova: Optional[dict] = None
    gabarito: Optional[dict] = None


def agrupar_por_dia(manifesto: dict) -> list:
    grupos: dict = {}
    for entrada in manifesto.values():
        chave = (entrada["ano"], entrada["dia"], entrada.get("aplicacao", "regular"))
        g = grupos.setdefault(chave, Grupo(*chave))
        if entrada["tipo"] == "prova":
            g.prova = entrada
        elif entrada["tipo"] == "gabarito":
            g.gabarito = entrada
    return [grupos[k] for k in sorted(grupos)]


def _cor_caderno(linhas: list, fallback: Optional[str]) -> Optional[str]:
    for ln in linhas[:60]:
        if re.search(r"(?i)caderno", ln.texto):
            m = COR_RE.search(ln.texto)
            if m:
                return m.group(1).lower()
    return fallback


def _letra_microdados_inep(arquivo: Path, ref: dict) -> Optional[str]:
    """TX_GABARITO do item (CO_PROVA, CO_ITEM) no itens_prova_{ano}.csv do INEP."""
    with arquivo.open(encoding="latin-1", newline="") as fh:
        for r in csv.DictReader(fh, delimiter=";"):
            if (int(r["CO_PROVA"]), int(r["CO_ITEM"])) == (ref["co_prova"], ref["co_item"]):
                return r["TX_GABARITO"]
    return None


# tipo de fonte -> (arquivo, ref) -> letra oficial (None = item ausente)
VERIFICADORES_GABARITO = {"microdados_inep": _letra_microdados_inep}


def carregar_revisoes_gabarito(caminho: Path) -> dict:
    """(ano, area, numero) -> {'letra', 'fonte'} ou {'motivo'} (sem gabarito oficial).

    Confere o sha256 de cada fonte e cada letra contra ela; levanta se divergir."""
    if not caminho.exists():
        LOG.warning("revisões de gabarito não encontradas (%s) — só o PDF vale", caminho)
        return {}
    dados = ler_json(caminho)
    fontes: dict = {}
    for nome, f in dados.get("fontes", {}).items():
        arquivo = caminho.parent / f["arquivo"]
        sha = hashlib.sha256(arquivo.read_bytes()).hexdigest()
        if sha != f["sha256"]:
            raise ValueError(f"fonte de gabarito {nome}: sha256 de {arquivo} não confere")
        fontes[nome] = (f, arquivo, VERIFICADORES_GABARITO[f["tipo"]])
    idx: dict = {}
    for it in dados.get("itens", []):
        chave = (it["ano"], it["area"], it["numero"])
        f, arquivo, letra_oficial = fontes[it["fonte"]]
        oficial = letra_oficial(arquivo, it["ref"])
        if oficial != it["letra"]:
            raise ValueError(f"revisão de gabarito {chave}: letra {it['letra']} ≠ "
                             f"{oficial} em {f['arquivo']} {it['ref']}")
        ref = ", ".join(f"{k.upper()} {v}" for k, v in it["ref"].items())
        idx[chave] = {"letra": it["letra"], "fonte": f"{f['descricao']} ({ref})"}
    for it in dados.get("sem_gabarito", []):
        idx[(it["ano"], it["area"], it["numero"])] = {"motivo": it["motivo"]}
    return idx


def aplicar_revisoes_gabarito(ano: int, questoes: list, rev_gab: dict) -> None:
    """Revisão de gabarito vence o PDF; avisa se a letra divergir."""
    for q in questoes:
        ext = rev_gab.get((ano, q.area_codigo, q.numero))
        if ext is None:
            continue
        if "motivo" in ext:
            q.letra_correta = None
            q.motivo_sem_gabarito = ext["motivo"]
            continue
        if q.letra_correta and q.letra_correta != ext["letra"]:
            LOG.warning("%s %s Q%d: gabarito PDF %s ≠ revisão %s (vale a revisão)",
                        ano, q.area_codigo, q.numero, q.letra_correta, ext["letra"])
        q.letra_correta = ext["letra"]
        q.fonte_gabarito = ext["fonte"]


def processar_grupo(g: Grupo, raw: Path, lingua_corpus: str,
                    rev_gab: Optional[dict] = None,
                    ao_descartar: Optional[Callable] = None) -> list:
    """Processa um dia (prova + gabarito) e devolve uma saída por área.

    ``ao_descartar`` é repassado a ``descartar_rotulos`` e ``segmentar`` (auditoria
    de descartes)."""
    if not g.prova:
        LOG.warning("%s/d%s: sem prova no manifesto — pulando", g.ano, g.dia)
        return []
    prova_pdf = raw / g.prova["arquivo"]
    doc = fitz.open(prova_pdf)
    try:
        linhas = extrair_linhas(doc)
        faixas, le_faixa = detectar_faixas_area(linhas)
        if not faixas:
            LOG.error("%s/d%s: nenhuma faixa de área detectada no PDF", g.ano, g.dia)
            return []

        areas_detectadas = [c for c, _, _ in faixas]
        areas_manifesto = g.prova.get("areas")
        if areas_manifesto and set(areas_detectadas) != set(areas_manifesto):
            LOG.warning("%s/d%s: áreas do PDF %s ≠ manifesto %s (usando o PDF)",
                        g.ano, g.dia, areas_detectadas, areas_manifesto)

        questoes = segmentar(descartar_rotulos(linhas, ao_descartar), faixas, le_faixa,
                             ao_descartar)
        marcar_figuras(doc, questoes)
        marcar_descricoes(questoes)
        cor =_cor_caderno(linhas, g.prova.get("caderno_cor"))
    finally:
        doc.close()

    # gabarito
    gab: dict = {}
    anuladas: set = set()
    if g.gabarito:
        dg = fitz.open(raw / g.gabarito["arquivo"])
        try:
            gab, anuladas = parse_gabarito(dg, le_faixa)
        finally:
            dg.close()
    else:
        LOG.warning("%s/d%s: sem gabarito no manifesto", g.ano, g.dia)
    for q in questoes:
        q.anulada = q.numero in anuladas
        q.letra_correta = gab.get((q.numero, q.lingua)) or gab.get((q.numero, None))
    aplicar_revisoes_gabarito(g.ano, questoes, rev_gab or {})

    for aviso in validar_cobertura_gabarito(questoes, gab):
        LOG.warning("%s/d%s: %s", g.ano, g.dia, aviso)

    aplicar_politica(questoes, lingua_corpus)
    marcar_revisao(questoes)

    # uma saída por área
    saidas: list = []
    por_area: dict = defaultdict(list)
    for q in questoes:
        por_area[q.area_codigo].append(q)
    for cod, _, _ in faixas:
        qs = sorted(por_area.get(cod, []), key=lambda q: q.chave())
        saidas.append(montar_saida(g, cod, cor, lingua_corpus, qs))
    return saidas


def montar_saida(g: Grupo, area: str, cor: Optional[str],
                 lingua_corpus: str, questoes: list) -> dict:
    incluidas = [q for q in questoes if q.incluida_corpus]
    revisar = [q for q in incluidas if q.revisar_manual]
    return {
        "ano": g.ano,
        "aplicacao": g.aplicacao,
        "dia": g.dia,
        "area": area,
        "area_nome": AREA_NOME.get(area, area),
        "caderno_cor": cor,
        "lingua_corpus": lingua_corpus,
        "fonte": {
            "prova": g.prova["arquivo"] if g.prova else None,
            "prova_sha256": g.prova.get("sha256") if g.prova else None,
            "gabarito": g.gabarito["arquivo"] if g.gabarito else None,
            "gabarito_sha256": g.gabarito.get("sha256") if g.gabarito else None,
        },
        "gerado_em": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "stats": {
            "total": len(questoes),
            "incluidas": len(incluidas),
            "revisar_manual": len(revisar),
            "com_descricao": sum(1 for q in incluidas if q.depende_descricao),
            "excluidas_imagem": sum(1 for q in questoes if q.motivo_exclusao == MOTIVO_FIGURA),
            "excluidas_lingua": sum(1 for q in questoes if q.motivo_exclusao and q.motivo_exclusao.startswith("língua")),
            "anuladas": sum(1 for q in questoes if q.anulada),
            "sem_gabarito": sum(1 for q in questoes if q.letra_correta is None and not q.anulada),
            "alternativas_incompletas": sum(
                1 for q in questoes if _n_alts_preenchidas(q) != 5),
        },
        "questoes": [
            {
                "numero": q.numero,
                "lingua": q.lingua,
                "enunciado": q.enunciado,
                "alternativas": q.alternativas,
                "letra_correta": q.letra_correta,
                "fonte_gabarito": q.fonte_gabarito,
                "tem_imagem": q.tem_imagem,
                "depende_descricao": q.depende_descricao,
                "anulada": q.anulada,
                "incluida_corpus": q.incluida_corpus,
                "motivo_exclusao": q.motivo_exclusao,
                "revisar_manual": q.revisar_manual,
                "motivo_revisao": q.motivo_revisao,
                "paginas": q.paginas,
            }
            for q in questoes
        ],
    }


# --- Interface de biblioteca --------------------------------------------------


REVISOES_GABARITO = Path(__file__).resolve().parent.parent / "data" / "revisoes" / "revisoes_gabarito.json"


def gerar_saidas(raw: Path, lingua_corpus: str,
                 only: Optional[Iterable[int]] = None,
                 revisoes_gabarito: Path = REVISOES_GABARITO) -> Iterable[dict]:
    """Itera as saídas (uma por edição × área) EM MEMÓRIA — interface consumida
    por ``carregar_bd.py``. Deixa exceções propagarem (o loader quer falhar alto)."""
    manifesto = carregar_manifesto(raw / "manifest.json")
    grupos = agrupar_por_dia(manifesto)
    rev_gab = carregar_revisoes_gabarito(revisoes_gabarito)
    if only:
        alvo = set(only)
        grupos = [g for g in grupos if g.ano in alvo]
    for g in grupos:
        yield from processar_grupo(g, raw, lingua_corpus, rev_gab)


# --- IO ----------------------------------------------------------------------


def carregar_manifesto(caminho: Path) -> dict:
    return ler_json(caminho)


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(
        description="Extrai questões + gabarito dos PDFs do ENEM para JSON.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--raw", type=Path, default=raiz / "data" / "raw",
                   help="diretório com os PDFs e o manifest.json")
    p.add_argument("--revisoes-gabarito", type=Path, default=REVISOES_GABARITO,
                   help="revisões de gabarito de fonte oficial fora do PDF (ex.: microdados)")
    p.add_argument("--dump-json", type=Path, default=None, metavar="DIR",
                   help="(debug) escreve um JSON por prova nesse diretório; sem isto, "
                        "só parseia e reporta — a gravação no BD é feita por carregar_bd.py")
    p.add_argument("--lingua", choices=list(LINGUAS), default="ingles",
                   help="língua mantida no corpus nos itens de Língua Estrangeira")
    p.add_argument("--only", type=int, nargs="+", metavar="ANO", default=None,
                   help="processa apenas estes anos")
    return p.parse_args(argv)


def main(argv: Optional[list] = None) -> int:
    args = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    manifesto = carregar_manifesto(args.raw / "manifest.json")
    grupos = agrupar_por_dia(manifesto)
    if args.only:
        grupos = [g for g in grupos if g.ano in set(args.only)]
    rev_gab = carregar_revisoes_gabarito(args.revisoes_gabarito)

    processadas = 0
    falhas: list = []
    for g in grupos:
        try:
            for saida in processar_grupo(g, args.raw, args.lingua, rev_gab):
                s = saida["stats"]
                LOG.info("OK %s/%s_%s  [%d itens: %d corpus (%d c/ descrição, %d p/ revisar) | %d img, %d língua, %d anul, %d alt≠5]",
                         g.ano, g.aplicacao, saida["area"], s["total"], s["incluidas"],
                         s["com_descricao"], s["revisar_manual"], s["excluidas_imagem"], s["excluidas_lingua"],
                         s["anuladas"], s["alternativas_incompletas"])
                if args.dump_json:
                    destino = args.dump_json / str(g.ano) / f"{g.ano}_{g.aplicacao}_{saida['area']}.json"
                    escrever_json_atomico(destino, saida)
                    LOG.info("   ↳ json: %s", destino)
                processadas += 1
        except Exception as exc:  # noqa: BLE001
            falhas.append(f"{g.ano}/d{g.dia}: {exc}")
            LOG.error("ERRO %s/d%s: %s", g.ano, g.dia, exc)

    LOG.info("\n— %d prova(s) processada(s), %d falha(s) —", processadas, len(falhas))
    for f in falhas:
        LOG.info("  %s", f)
    return 1 if falhas else 0


if __name__ == "__main__":
    sys.exit(main())
