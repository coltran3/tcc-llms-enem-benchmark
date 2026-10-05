"""Validação de cobertura do gabarito."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import parse_provas as pp  # noqa: E402


def _q(numero, letra_correta, anulada=False):
    """validar_cobertura_gabarito só lê numero/letra_correta/anulada."""
    return SimpleNamespace(numero=numero, letra_correta=letra_correta, anulada=anulada)


class TestValidarCoberturaGabarito(unittest.TestCase):
    def test_gabarito_vazio_sem_avisos(self):
        # Sem gabarito carregado, não há o que validar (não spamma).
        self.assertEqual(pp.validar_cobertura_gabarito([_q(1, None)], {}), [])

    def test_cobertura_completa_sem_avisos(self):
        questoes = [_q(1, "A"), _q(2, "B")]
        gab = {(1, None): "A", (2, None): "B"}
        self.assertEqual(pp.validar_cobertura_gabarito(questoes, gab), [])

    def test_numero_no_gabarito_sem_questao_parseada(self):
        # gabarito tem resposta p/ a 3, que não foi parseada -> sinal de drift.
        questoes = [_q(1, "A")]
        gab = {(1, None): "A", (3, None): "C"}
        avisos = pp.validar_cobertura_gabarito(questoes, gab)
        self.assertTrue(any("[3]" in a and "sem questão parseada" in a for a in avisos))

    def test_questao_sem_resposta_e_nao_anulada(self):
        questoes = [_q(1, "A"), _q(2, None)]
        gab = {(1, None): "A"}
        avisos = pp.validar_cobertura_gabarito(questoes, gab)
        self.assertTrue(any("[2]" in a and "sem resposta" in a for a in avisos))

    def test_anulada_nao_gera_aviso_de_sem_resposta(self):
        questoes = [_q(1, "A"), _q(2, None, anulada=True)]
        gab = {(1, None): "A"}
        avisos = pp.validar_cobertura_gabarito(questoes, gab)
        self.assertFalse(any("sem resposta" in a for a in avisos))


def _ln(texto, alt=None, y0=0.0, x0=31.0, pagina=1, coluna=0, altura=12.0):
    return pp.Linha(pagina, coluna, x0, y0, y0 + altura, texto, alt)


class TestParseCorpo(unittest.TestCase):
    ALTS = [("A", "um."), ("B", "dois."), ("C", "três."), ("D", "quatro."), ("E", "cinco.")]

    def test_separadores_de_todas_as_epocas(self):
        for sep in ("\t ", " \t ", "  ", "\t"):
            with self.subTest(sep=repr(sep)):
                corpo = [_ln("Comando da questão")] + [
                    _ln(f"{L}{sep}{t}", L, y0=20 + i * 14) for i, (L, t) in enumerate(self.ALTS)]
                enun, alts = pp._parse_corpo(corpo)
                self.assertEqual(enun, "Comando da questão")
                self.assertEqual(alts, dict(self.ALTS))

    def test_letra_duplicada_nao_sobrescreve(self):
        corpo = [_ln("Comando"), _ln("A\t primeira", "A", y0=20), _ln("A\t", "A", y0=22),
                 _ln("linha", x0=48, y0=32), _ln("B\t b.", "B", y0=46), _ln("B\t", "B", y0=48),
                 _ln("C\t c.", "C", y0=60), _ln("D\t d.", "D", y0=74), _ln("E\t e.", "E", y0=88)]
        _, alts = pp._parse_corpo(corpo)
        self.assertEqual(alts["A"], "primeira linha")
        self.assertEqual(alts["B"], "b.")

    def test_letra_sem_alt_nao_abre_alternativa(self):
        corpo = [_ln("A Minor Bird")] + [
            _ln(f"{L}\t{t}", L, y0=20 + i * 14) for i, (L, t) in enumerate(self.ALTS)]
        enun, alts = pp._parse_corpo(corpo)
        self.assertEqual(enun, "A Minor Bird")
        self.assertEqual(len(alts), 5)

    def test_letra_solta_com_texto_abaixo_e_sequencial(self):
        corpo = [_ln("Comando")]
        for i, (L, t) in enumerate(self.ALTS):
            corpo += [_ln(f"{L}\t", L, y0=20 + i * 30), _ln(t, x0=60, y0=25 + i * 30)]
        _, alts = pp._parse_corpo(corpo)
        self.assertEqual(alts, dict(self.ALTS))

    def test_letra_centrada_em_bloco_nao_atribui(self):
        corpo = [_ln("Comando")]
        for i, (L, t) in enumerate(self.ALTS):
            base = 20 + i * 50
            corpo += [_ln("descrição topo", x0=60, y0=base), _ln(f"{L}", L, y0=base + 10),
                      _ln(t, x0=60, y0=base + 8), _ln("descrição fim", x0=60, y0=base + 20)]
        corpo.sort(key=lambda l: l.ordem)
        _, alts = pp._parse_corpo(corpo)
        self.assertEqual(alts, {})


class TestRuido(unittest.TestCase):
    def test_rodape_com_bullet(self):
        self.assertTrue(pp._eh_ruido("–LC • 1º DIA • CADERNO 9 • LARANJA–", 741.0))

    def test_titulo_de_area_inteiro_e_quebrado(self):
        for t in ("LINGUAGENS, CÓDIGOS E SUAS TECNOLOGIAS E REDAÇÃO",
                  "CIÊNCIAS HUMANAS E SUAS TECNOLOGIAS", "E SUAS TECNOLOGIAS"):
            self.assertTrue(pp._eh_ruido(t, 400.0), t)
        self.assertFalse(pp._eh_ruido("Matemática", 400.0))

    def test_numero_de_pagina(self):
        self.assertTrue(pp._eh_ruido("4 ", 753.3))
        self.assertTrue(pp._eh_ruido("6", 740.4, pagina=6))
        self.assertFalse(pp._eh_ruido("6", 740.4, pagina=7))
        self.assertFalse(pp._eh_ruido("6", 400.0, pagina=6))


ALTS_OK = {L: L.lower() for L in pp.LETRAS}


def _questao(enunciado="Comando", alternativas=None, tem_imagem=False):
    return pp.Questao(numero=1, lingua=None, enunciado=enunciado,
                      alternativas=dict(ALTS_OK if alternativas is None else alternativas),
                      area_codigo="MT", paginas=[1], tem_imagem=tem_imagem, letra_correta="A")


class TestDescricao(unittest.TestCase):
    def test_bloco_no_enunciado_ou_alternativa(self):
        for enun, alts in (("Descrição do gráfico: barras crescentes. Qual?", None),
                           ("Comando", {**ALTS_OK, "C": "Descrição da figura 2: um cubo."})):
            with self.subTest(enun=enun):
                q = _questao(enun, alts)
                pp.marcar_descricoes([q])
                self.assertTrue(q.depende_descricao)

    def test_prosa_nao_conta(self):
        for enun in ("A descrição do espaço, como em: “Nesta sala”.",
                     "Pela descrição da paisagem, o texto conclui algo."):
            with self.subTest(enun=enun):
                q = _questao(enun)
                pp.marcar_descricoes([q])
                self.assertFalse(q.depende_descricao)


class TestPolitica(unittest.TestCase):
    def _aplicar(self, enunciado, tem_imagem):
        q = _questao(enunciado, tem_imagem=tem_imagem)
        pp.marcar_descricoes([q])
        pp.aplicar_politica([q], "ingles")
        return q

    def test_figura_com_descricao_entra(self):
        q = self._aplicar("Descrição da figura: um triângulo. Calcule a área.", True)
        self.assertTrue(q.incluida_corpus)
        self.assertTrue(q.depende_descricao)

    def test_figura_sem_descricao_sai(self):
        q = self._aplicar("Observe a figura. Calcule a área.", True)
        self.assertFalse(q.incluida_corpus)
        self.assertEqual(q.motivo_exclusao, pp.MOTIVO_FIGURA)

    def test_descricao_sem_figura_detectada_entra_marcada(self):
        q = self._aplicar("Descrição do quadro: duas colunas. Qual?", False)
        self.assertTrue(q.incluida_corpus)
        self.assertTrue(q.depende_descricao)


class TestDecorativo(unittest.TestCase):
    def test_faixa_que_vaza_a_borda(self):
        self.assertTrue(pp._decorativo(pp.fitz.Rect(-10, -13, 12, 794), 595, 842))
        self.assertTrue(pp._decorativo(pp.fitz.Rect(10, 10, 590, 830), 595, 842))
        self.assertFalse(pp._decorativo(pp.fitz.Rect(31, 174, 536, 334), 595, 842))


class TestToUnicode(unittest.TestCase):
    def test_ler_bfchar_e_bfrange(self):
        cmap = ("1 beginbfchar\n<20> <0020>\nendbfchar\n"
                "2 beginbfrange\n<41> <43> <0061>\n<50> <51> [<00E9> <00E7>]\nendbfrange")
        self.assertEqual(pp._ler_tounicode(cmap),
                         {0x20: " ", 0x41: "a", 0x42: "b", 0x43: "c", 0x50: "é", 0x51: "ç"})

    def test_tabela_arial(self):
        self.assertEqual("".join(pp.ARIAL_GID[g] for g in (70, 82, 80, 3, 112)), "com é")


if __name__ == "__main__":
    unittest.main()
