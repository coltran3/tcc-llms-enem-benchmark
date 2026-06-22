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


if __name__ == "__main__":
    unittest.main()
