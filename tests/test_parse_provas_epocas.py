"""Segmentação e alternativas A–E em amostras reais de cada época.
Pulados sem os PDFs (não versionados; ver download_provas.py)."""
import sys
import unittest
from functools import lru_cache
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

import fitz  # noqa: E402

import parse_provas as pp  # noqa: E402

RAW = RAIZ / "data" / "raw"


def _pdf(ano: int, dia: int) -> Path:
    achados = sorted((RAW / str(ano)).glob(f"{ano}_prova_d{dia}_*.pdf"))
    return achados[0] if achados else RAW / str(ano) / "ausente.pdf"


@lru_cache(maxsize=None)
def _questoes(ano: int, dia: int) -> dict:
    doc = fitz.open(_pdf(ano, dia))
    try:
        linhas = pp.extrair_linhas(doc)
    finally:
        doc.close()
    faixas, le_faixa = pp.detectar_faixas_area(linhas)
    return {q.chave(): q for q in pp.segmentar(linhas, faixas, le_faixa)}


# (ano, dia, número, língua, área, trecho do enunciado, alternativas A–E)
AMOSTRAS = [
    (2016, 1, 1, "", "CH", "Regras para orientação do espírito", (
        "investigação de natureza empírica.",
        "retomada da tradição intelectual.",
        "imposição de valores ortodoxos.",
        "autonomia do sujeito pensante.",
        "liberdade do agente moral.")),
    (2016, 2, 100, "", "LC", "Três estudos de um autorretrato", (
        "da adesão à estética do grotesco, herdada do romantismo europeu, que trouxe "
        "novas possibilidades de representação.",
        "das catástrofes que assolaram o século XX e da descoberta de uma realidade "
        "psíquica pela psicanálise.",
        "da opção em demonstrarem oposição aos limites estéticos da revolução "
        "permanente trazida pela arte moderna.",
        "do posicionamento do artista do século XX contra a negação do passado, que se "
        "torna prática dominante na sociedade burguesa.",
        "da intenção de garantir uma forma de criar obras de arte independentes da "
        "matéria presente em sua história pessoal.")),
    (2020, 1, 4, "ingles", "LC", "“fault” e “blame”", (
        "culpa por não poder cuidar do pássaro.",
        "atitude errada por querer matar o pássaro.",
        "necessidade de entender o silêncio do pássaro.",
        "sensibilização com relação à natureza do pássaro.",
        "irritação quanto à persistência do canto do pássaro.")),
    (2020, 1, 3, "espanhol", "LC", "Relatos Salvajes", (
        "cômico como fuga da sociedade diante de situações violentas.",
        "estado de apatia da sociedade perante a violência rotineira do mundo atual.",
        "empecilho para o espectador vivenciar a violência bruta na realidade e na ficção.",
        "sotaque reforçado dos personagens a fim de marcar o espaço do cinema argentino.",
        "autorreconhecimento diante dos diversos tipos de comportamento humano frente "
        "à violência.")),
    (2021, 1, 1, "espanhol", "LC", "la guillotina del siglo 21", (
        "oferecer recursos com funções múltiplas.",
        "reunir usuários com ideias semelhantes.",
        "divulgar informação instantânea.",
        "organizar movimentos sociais.",
        "assumir utilidade jurídica.")),
    (2022, 1, 2, "espanhol", "LC", "un mañana sin sol", (
        "descaso diante da problemática de crianças em situação de rua.",
        "violência característica do cotidiano das grandes metrópoles.",
        "estímulo à mendicância nos centros urbanos.",
        "tendência de informalização do trabalho.",
        "falta de serviços de saúde adequados.")),
    (2023, 2, 99, "", "CN", "síndrome de Down", (
        "todos normais.",
        "todos tetrassômicos.",
        "apenas normais ou tetrassômicos.",
        "apenas trissômicos ou tetrassômicos.",
        "normais, trissômicos ou tetrassômicos.")),
    (2024, 1, 50, "", "CH", "As novelas brasileiras", (
        "cultural, ao subjetivarem costumes da teledramaturgia estrangeira.",
        "econômico, ao importarem confecções de estilistas famosos.",
        "geográfico, ao encurtarem distâncias de caráter ideológico.",
        "antropológico, ao adaptarem valores de povos tradicionais.",
        "político, ao adotarem sistemas de governos democráticos.")),
    (2024, 2, 140, "", "MT", "Renzo Piano", (
        "4,18.", "8,36.", "41,80.", "83,60.", "418,00.")),
    (2025, 1, 60, "", "CH", "Jacques Derrida", (
        "Casos de desobediência civil.",
        "Repressões do aparato estatal.",
        "Conflitos de natureza intercontinental.",
        "Manifestações do movimento sindical.",
        "Mobilizações de agremiações estudantis.")),
    (2025, 2, 95, "", "CN", "lipase ácida", (
        "Lisossomos.", "Ribossomos.", "Mitocôndrias.", "Peroxissomos.",
        "Retículo endoplasmático liso.")),
]


class TestAmostrasPorEpoca(unittest.TestCase):
    def test_amostras(self):
        for ano, dia, numero, lingua, area, trecho, alts in AMOSTRAS:
            with self.subTest(ano=ano, dia=dia, numero=numero, lingua=lingua):
                if not _pdf(ano, dia).exists():
                    self.skipTest(f"PDF de {ano}/d{dia} não baixado")
                q = _questoes(ano, dia)[(numero, lingua)]
                self.assertEqual(q.area_codigo, area)
                self.assertIn(trecho, q.enunciado)
                self.assertEqual(q.alternativas, dict(zip(pp.LETRAS, alts)))


# Alternativas em bloco (ver _alternativa_em_bloco), vazias por desenho.
ALT_NAO_TEXTUAIS = {
    (2022, 2): [(122, ""), (123, ""), (128, ""), (131, "")],
    (2023, 2): [(98, "")],
}


class TestCincoAlternativas(unittest.TestCase):
    def test_2020_a_2023(self):
        for ano in range(2020, 2024):
            for dia in (1, 2):
                with self.subTest(ano=ano, dia=dia):
                    if not _pdf(ano, dia).exists():
                        self.skipTest(f"PDF de {ano}/d{dia} não baixado")
                    falhas = sorted(
                        q.chave() for q in _questoes(ano, dia).values()
                        if set(q.alternativas) != set(pp.LETRAS)
                        or pp._n_alts_preenchidas(q) != 5)
                    esperadas = sorted(ALT_NAO_TEXTUAIS.get((ano, dia), []))
                    self.assertEqual(falhas, esperadas)


@lru_cache(maxsize=None)
def _questoes_com_figuras(ano: int, dia: int) -> dict:
    doc = fitz.open(_pdf(ano, dia))
    try:
        linhas = pp.extrair_linhas(doc)
        faixas, le_faixa = pp.detectar_faixas_area(linhas)
        questoes = pp.segmentar(linhas, faixas, le_faixa)
        pp.marcar_figuras(doc, questoes)
    finally:
        doc.close()
    pp.marcar_descricoes(questoes)
    return {q.chave(): q for q in questoes}


# (ano, dia, número, língua, tem_imagem, depende_descricao)
FIGURAS = [
    (2024, 1, 6, "", False, False),     # tarja lateral decorativa não é figura
    (2024, 1, 17, "", False, False),
    (2024, 1, 22, "", False, False),
    (2021, 2, 146, "", True, True),     # figura com descrição
    (2022, 2, 109, "", True, False),    # figura sem descrição
    (2016, 1, 1, "", False, False),
]


class TestFiguraEDescricao(unittest.TestCase):
    def test_amostras(self):
        for ano, dia, numero, lingua, img, desc in FIGURAS:
            with self.subTest(ano=ano, dia=dia, numero=numero):
                if not _pdf(ano, dia).exists():
                    self.skipTest(f"PDF de {ano}/d{dia} não baixado")
                q = _questoes_com_figuras(ano, dia)[(numero, lingua)]
                self.assertEqual((q.tem_imagem, q.depende_descricao), (img, desc))


if __name__ == "__main__":
    unittest.main()
