#!/usr/bin/env python3
"""
Parsing das provas e gabaritos do ENEM (PDF -> JSON estruturado).

Segunda etapa da POC: lê os PDFs baixados por ``download_provas.py`` e extrai,
para cada questão, o enunciado, as alternativas A–E e a resposta oficial do
gabarito. Este módulo é uma BIBLIOTECA: ``processar_grupo`` devolve as questões
em memória (um dict por prova, edição × área) e quem grava no banco é
``carregar_bd.py``, que consome essas estruturas direto — NÃO há JSON
intermediário em disco. O CLI aqui só parseia e reporta; ``--dump-json DIR``
escreve os dicts em arquivo apenas para depuração.

Decisões de corpus (ver memória do projeto)
-------------------------------------------
Separa-se EXTRAÇÃO (fiel: todas as questões) de SELEÇÃO (política do corpus,
gravada como flag reversível, espelhando ``incluida_corpus``/``motivo_exclusao``
do schema):
  * Questões que dependem de imagem -> incluida_corpus=False
    (motivo "depende de elemento visual"). Detecção pela geometria do PDF.
  * Itens de Língua Estrangeira (LC): mantém-se uma língua (--lingua, padrão
    inglês); a outra entra com incluida_corpus=False.

Por que derivar metadados do PDF e não do manifesto
---------------------------------------------------
O ``manifest.json`` fixa dia->área e cor pelo layout pós-2017, o que é incorreto
para edições antigas (ex.: 2015 D1 = CH+CN, não LC+CH) e para cadernos que não
são azuis. Logo, **área, faixa de numeração e língua são derivadas do cabeçalho
do próprio PDF**; o manifesto só fornece ano/dia/aplicação e localiza arquivos.
Divergências viram avisos.

Estrutura dos PDFs (verificada em 2015 e 2025)
---------------------------------------------
  * Prova: 2 colunas (largura ~567pt, divisor x≈283). Ordem de leitura por
    coluna (esquerda inteira, depois direita). Marcador de item: "Questão NN"
    (2025) / "QUESTÃO NN" (2015). Alternativas: "A\\t...", continuação indentada.
    Subcabeçalho "(opção inglês)"/"(opção espanhol)" identifica a língua dos
    itens de LE; numeração contínua por dia (não reinicia por área).
  * Gabarito: 1 página, texto linear "QUESTÃO/GABARITO/nº/letra"; em LC há
    colunas INGLÊS e ESPANHOL para os itens de LE (duas respostas por número).

Uso
---
    python scripts/parse_provas.py                 # parseia tudo e reporta stats
    python scripts/parse_provas.py --lingua espanhol
    python scripts/parse_provas.py --only 2025     # só um ano
    python scripts/parse_provas.py --dump-json /tmp/dbg   # (debug) cospe os JSON
    # gravar no banco:  python scripts/carregar_bd.py
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

import fitz  # PyMuPDF

from cores import CORES

LOG = logging.getLogger("parse_provas")

# --- Constantes do domínio ---------------------------------------------------

COLUNA_DIVISOR_FRAC = 0.5      # fração da largura que separa as 2 colunas
BANDA_TOPO = 115.0            # y abaixo disto é cabeçalho (logo/título/barcode)
BANDA_RODAPE = 742.0         # y acima disto é rodapé (numeração/área corrente)
# Distinguir FIGURA (gráfico/foto/desenho — exclui a questão) de FÓRMULA inline
# renderizada como imagem (faixa baixa, da altura de uma linha — NÃO é figura).
# Figuras reais têm altura >= ~95pt; fórmulas/equações ficam abaixo disso.
# (2025 codifica figuras como raster; 2015 como vetor — ver constantes VEC abaixo.)
IMG_FIG_ALTURA_MIN = 95.0    # pt — altura mínima para contar como figura raster
IMG_FIG_AREA_MIN = 10000.0   # pt² — área mínima para contar como figura raster
# Questão que NÃO rendeu 5 alternativas textuais mas tem figura na sua região é
# visual: ou as alternativas são imagens (várias imagens pequenas empilhadas),
# ou o enunciado depende de uma figura (que também atrapalhou a extração). A
# fração achatada é texto (sem figura), então segue recuperável. O guard das "5
# alternativas" é o que torna seguro relaxar aqui — questões íntegras (tabela/
# moldura no corpo, mas 5 alternativas boas) ficam de fora. Imagem "de
# alternativa" é menor que uma figura de enunciado — daí um limiar próprio.
IMG_ALT_AREA_MIN = 3000.0    # pt² — área mínima p/ contar como imagem de alternativa
IMG_ALT_QTD_MIN = 3          # nº mínimo de imagens p/ "alternativas em imagem"
# Figuras vetoriais (gráficos/desenhos em traço, comuns nas provas até ~2019):
# uma figura tem ao menos um traço grande (caixa de eixos/contorno) e muitos
# segmentos; ruído (grades, barras de fração) tem só traços minúsculos.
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
ALT_RE = re.compile(r"^([A-E])\t\s*(.*)$")
RANGE_RE = re.compile(r"(?i)quest[õo]es\s+de\s+(\d{1,3})\s+a\s+(\d{1,3})")
# Cabeçalho de seção: a linha é SÓ o range (+ opcional "(opção …)"). Ancorado
# para não casar prosa de instrução ("ATENÇÃO: as questões de 91 a 95 são…").
HEADER_RANGE_RE = re.compile(
    r"(?i)^\s*quest[õo]es\s+de\s+\d{1,3}\s+a\s+\d{1,3}\s*(?:\(op[çc][ãa]o[^)]*\))?\s*$")
# Cabeçalho de TEXTO-BASE compartilhado por várias questões: "Texto para as
# Questões de X a Y." O texto que segue (até o 1º marcador "Questão X") serve a
# todo o intervalo e não se repete por item; é capturado e repetido em cada
# questão de [X, Y] para que nenhuma fique incompleta.
TEXTO_BASE_RE = re.compile(
    r"(?i)^\s*textos?\s+para\s+(?:as?\s+)?quest[õo]es\s+de\s+(\d{1,3})\s+a\s+(\d{1,3})\b")
OPCAO_RE = re.compile(r"(?i)\(op[çc][ãa]o\s+(ingl[êe]s|espanhol)\)")
COR_RE = re.compile(r"(?i)\b(" + "|".join(CORES) + r")\b")  # CORES compartilhada com download_provas
BARCODE_RE = re.compile(r"^\*[0-9A-Z]+\*$")
WATERMARK_RE = re.compile(r"(?i)^(enem\s*\d{4}){2,}")
# Sinais de fórmula/símbolo que a extração de texto costuma corromper (CN/MT).
MATH_SIMBOLO_RE = re.compile(
    r"[λπΩμθαβγδΔΣσφψω√∑∫∂∇≤≥≠≈±∓×÷·∙∞°′″²³¹⁰⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉½¼¾]")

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

    @property
    def ordem(self) -> tuple:
        """Chave de ordenação na ordem de leitura (página, coluna, y)."""
        return (self.pagina, self.coluna, self.y0)


@dataclass
class Questao:
    numero: int
    lingua: Optional[str]            # 'ingles' | 'espanhol' | None
    enunciado: str
    alternativas: dict              # {'A': '...', ..., 'E': '...'}
    area_codigo: str
    paginas: list                   # páginas (1-based) que o item ocupa
    tem_imagem: bool = False
    anulada: bool = False
    letra_correta: Optional[str] = None
    incluida_corpus: bool = True
    motivo_exclusao: Optional[str] = None
    revisar_manual: bool = False    # no corpus, mas com qualidade a conferir
    motivo_revisao: Optional[str] = None
    # interno (não serializado): regiões para casar imagens
    _ordem_inicio: tuple = field(default=None, repr=False)

    def chave(self) -> tuple:
        return (self.numero, self.lingua or "")


# --- Leitura e ordenação das linhas -----------------------------------------


def _normalizar(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(c for c in s if not unicodedata.combining(c))
    return s.upper().strip()


def _coluna(x0: float, largura: float) -> int:
    """Coluna pela BORDA ESQUERDA, não pelo centro: linhas de largura cheia
    (passagens de leitura, x0 pequeno) e elementos centralizados ficam na coluna
    esquerda; só conteúdo que começa após o divisor (x0≈286) vai para a direita.
    Classificar pelo centro jogaria linhas largas para a direita e embaralharia
    a ordem de leitura."""
    return 0 if x0 < largura * COLUNA_DIVISOR_FRAC else 1


def _eh_ruido(texto: str, y0: float) -> bool:
    """Linhas de cabeçalho/rodapé que não fazem parte de nenhuma questão."""
    t = texto.strip()
    if not t:
        return True
    if BARCODE_RE.match(t) or WATERMARK_RE.match(t):
        return True
    # rodapé institucional: "ÁREA ... | Nº DIA | CADERNO N | COR"
    if "|" in t and re.search(r"(?i)\bdia\b|caderno", t):
        return True
    # número de página / ano isolado nas bandas de topo/rodapé
    if re.fullmatch(r"\d{4}", t) and (y0 < BANDA_TOPO or y0 > BANDA_RODAPE):
        return True
    return False


def extrair_linhas(doc: fitz.Document) -> list:
    """Todas as linhas de texto do PDF em ordem de leitura (página, coluna, y)."""
    linhas: list = []
    for pno in range(doc.page_count):
        pg = doc[pno]
        largura = pg.rect.width
        for bloco in pg.get_text("dict")["blocks"]:
            if bloco.get("type", 0) != 0:   # 0 = texto
                continue
            for ln in bloco["lines"]:
                texto = "".join(sp["text"] for sp in ln["spans"])
                if not texto.strip():
                    continue
                x0, y0, x1, y1 = ln["bbox"]
                coluna = _coluna(x0, largura)
                linhas.append(Linha(pno + 1, coluna, x0, y0, y1, texto))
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


# --- Segmentação em questões -------------------------------------------------


def segmentar(linhas: list, faixas: list, le_faixa: Optional[tuple]) -> list:
    """Quebra o fluxo de linhas em questões pelos marcadores "Questão NN".

    Mantém o contexto de língua dos subcabeçalhos "(opção …)" e o aplica só aos
    itens dentro da faixa de LE (os demais ficam com lingua=None). Blocos de
    TEXTO-BASE ("Texto para as Questões de X a Y") são capturados à parte e
    repetidos no enunciado de cada questão do intervalo (senão Q-X..Y, que só
    trazem o comando, ficariam incompletas — sem o texto que devem interpretar).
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
            if _eh_ruido(t, ln.y0) or re.fullmatch(r"\d{1,3}", t):
                continue             # ruído ou número de linha na margem do texto
            base_buf.append(t)
            continue
        if atual is None:
            continue
        if _eh_ruido(ln.texto, ln.y0) or HEADER_RANGE_RE.match(ln.texto.strip()):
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
    """Separa enunciado das alternativas A–E numa lista de linhas da questão."""
    enun_linhas: list = []
    alternativas: dict = {}
    atual_letra: Optional[str] = None
    em_alternativas = False
    for ln in corpo:
        m = ALT_RE.match(ln.texto)
        if m and (m.group(1) == "A" or em_alternativas):
            em_alternativas = True
            atual_letra = m.group(1)
            alternativas[atual_letra] = m.group(2).strip()
        elif em_alternativas and atual_letra:
            alternativas[atual_letra] += " " + ln.texto.strip()
        else:
            enun_linhas.append(ln.texto.strip())
    enun = _limpar(" ".join(enun_linhas))
    alternativas = {k: _limpar(v) for k, v in alternativas.items()}
    return enun, alternativas


def _limpar(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("\t", " ")).strip()


# --- Figuras (raster + vetor) ------------------------------------------------


def _regioes(questoes: list) -> list:
    """[(questao, ordem_inicio, ordem_fim)] na ordem de leitura."""
    marks = sorted(questoes, key=lambda q: q._ordem_inicio)
    regs = []
    for i, q in enumerate(marks):
        fim = marks[i + 1]._ordem_inicio if i + 1 < len(marks) \
            else (q._ordem_inicio[0], q._ordem_inicio[1], 1e9)
        regs.append((q, q._ordem_inicio, fim))
    return regs


def _questao_em(regs: list, pos: tuple):
    for q, ini, fim in regs:
        if ini <= pos < fim:
            return q
    return None


def marcar_figuras(doc: fitz.Document, questoes: list) -> None:
    """Marca tem_imagem nas questões cuja região contém uma FIGURA.

    Duas situações, ambas nos dois modos de codificação (raster ≈2025, vetor
    ≈2015), atribuindo cada elemento à questão cuja faixa o contém na ordem de
    leitura (página, coluna, y):
      1. FIGURA NO ENUNCIADO — bloco raster alto/grande ou traço vetorial grande
         e com muitos segmentos. Vale para qualquer questão.
      2. ALTERNATIVAS EM IMAGEM / ENUNCIADO COM FIGURA — questão que NÃO rendeu
         5 alternativas textuais e cuja região tem figura (≥3 imagens pequenas,
         ou figura vetorial). Limiar relaxado, seguro só porque o guard das "5
         alternativas" exclui questões íntegras com tabela/moldura no corpo.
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
        # --- raster ---
        vistos = set()
        for img in pg.get_images(full=True):
            xref = img[0]
            if xref in vistos:
                continue
            vistos.add(xref)
            for r in pg.get_image_rects(xref):
                yc = (r.y0 + r.y1) / 2
                if yc < BANDA_TOPO or yc > BANDA_RODAPE:
                    continue
                q = _questao_em(regs, (pagina, _coluna(r.x0, W), yc))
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
            if r.width <= 0 or r.height <= 0:
                continue
            if r.width > 0.85 * W and r.height > 0.85 * H:   # borda/fundo
                continue
            if r.x0 < -5 or r.y0 < -5:                       # fora da página
                continue
            area = r.width * r.height
            if area < VEC_SEG_AREA_MIN:
                continue
            yc = (r.y0 + r.y1) / 2
            if yc < BANDA_TOPO or yc > BANDA_RODAPE:
                continue
            q = _questao_em(regs, (pagina, _coluna(r.x0, W), yc))
            if q is not None:
                vec_qtd[id(q)] += 1
                vec_maior[id(q)] = max(vec_maior[id(q)], area)
    for q in questoes:
        # 1. figura vetorial grande no enunciado (regra existente)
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
    como "Anulado(a)" no lugar da letra. Tokeniza e varre número + letras/anulado.
    """
    texto = "\n".join(doc[p].get_text("text") for p in range(doc.page_count))
    tokens = [t.strip() for t in texto.split("\n") if t.strip()]
    gab: dict = {}
    anuladas: set = set()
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


# --- Política de corpus ------------------------------------------------------


def _n_alts_preenchidas(q: Questao) -> int:
    """Quantas das alternativas A–E têm texto (não vazias)."""
    return sum(1 for L in LETRAS if q.alternativas.get(L, "").strip())


def aplicar_politica(questoes: list, lingua_corpus: str) -> None:
    for q in questoes:
        if q.anulada:
            q.incluida_corpus = False
            q.motivo_exclusao = "anulada pelo INEP"
        elif q.tem_imagem:
            q.incluida_corpus = False
            q.motivo_exclusao = "depende de elemento visual"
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


def marcar_revisao(questoes: list) -> None:
    """Sinaliza questões NO corpus cuja qualidade precisa de conferência humana:
    notação matemática possivelmente corrompida (CN/MT) e enunciado curto
    (provável texto-base compartilhado ausente). Não exclui — só marca."""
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


def processar_grupo(g: Grupo, raw: Path, lingua_corpus: str) -> list:
    """Processa um dia (prova + gabarito) e devolve uma saída por área."""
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

        questoes = segmentar(linhas, faixas, le_faixa)
        marcar_figuras(doc, questoes)
        cor = _cor_caderno(linhas, g.prova.get("caderno_cor"))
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
            "excluidas_imagem": sum(1 for q in questoes if q.motivo_exclusao == "depende de elemento visual"),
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
                "tem_imagem": q.tem_imagem,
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


def gerar_saidas(raw: Path, lingua_corpus: str,
                 only: Optional[Iterable[int]] = None) -> Iterable[dict]:
    """Itera as saídas (uma por edição × área) parseadas dos PDFs, EM MEMÓRIA.

    Interface usada por ``carregar_bd.py`` para gravar direto no banco sem passar
    por um JSON intermediário em disco. Lê o manifesto, agrupa por dia e delega a
    ``processar_grupo``. Deixa exceções propagarem (o loader quer falhar alto)."""
    manifesto = carregar_manifesto(raw / "manifest.json")
    grupos = agrupar_por_dia(manifesto)
    if only:
        alvo = set(only)
        grupos = [g for g in grupos if g.ano in alvo]
    for g in grupos:
        yield from processar_grupo(g, raw, lingua_corpus)


# --- IO ----------------------------------------------------------------------


def carregar_manifesto(caminho: Path) -> dict:
    with caminho.open(encoding="utf-8") as fh:
        return json.load(fh)


def escrever_json_atomico(caminho: Path, dados: dict) -> None:
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_suffix(caminho.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(dados, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(caminho)


# --- CLI ---------------------------------------------------------------------


def parse_args(argv: Optional[list] = None) -> argparse.Namespace:
    raiz = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(
        description="Extrai questões + gabarito dos PDFs do ENEM para JSON.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    p.add_argument("--raw", type=Path, default=raiz / "data" / "raw",
                   help="diretório com os PDFs e o manifest.json")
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

    processadas = 0
    falhas: list = []
    for g in grupos:
        try:
            for saida in processar_grupo(g, args.raw, args.lingua):
                s = saida["stats"]
                LOG.info("OK %s/%s_%s  [%d itens: %d corpus (%d p/ revisar) | %d img, %d língua, %d anul, %d alt≠5]",
                         g.ano, g.aplicacao, saida["area"], s["total"], s["incluidas"],
                         s["revisar_manual"], s["excluidas_imagem"], s["excluidas_lingua"],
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
