"""Métricas da etapa 5 como funções puras sobre DataFrames (sem rede nem banco).
Pula se o pandas não estiver instalado, mantendo o resto da suíte stdlib-only."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

try:
    import pandas as pd
    import estatisticas as es
    TEM_PANDAS = True
except ImportError:
    TEM_PANDAS = False


@unittest.skipUnless(TEM_PANDAS, "pandas não instalado")
class TestAcuracia(unittest.TestCase):
    def _df(self, linhas):
        # colunas usadas pelas métricas de acurácia: modelo, area, acerto
        return pd.DataFrame(linhas, columns=["modelo", "area", "acerto"])

    def test_acuracia_geral_por_modelo(self):
        df = self._df([
            ("M1", "MT", True), ("M1", "MT", False),
            ("M1", "CN", True), ("M1", "CN", True),  # M1: 3/4 = 0.75
            ("M2", "MT", False), ("M2", "MT", False),  # M2: 0/2 = 0.0
        ])
        g = es.acuracia_geral(df).set_index("modelo")
        self.assertAlmostEqual(g.loc["M1", "acuracia"], 0.75)
        self.assertEqual(g.loc["M1", "n_execucoes"], 4)
        self.assertAlmostEqual(g.loc["M2", "acuracia"], 0.0)
        # ordenada por acurácia desc: M1 antes de M2
        self.assertEqual(list(es.acuracia_geral(df)["modelo"]), ["M1", "M2"])

    def test_acuracia_por_area(self):
        df = self._df([
            ("M1", "MT", True), ("M1", "MT", False),  # MT: 0.5
            ("M1", "CN", True), ("M1", "CN", True),    # CN: 1.0
        ])
        g = es.acuracia_por_area(df).set_index(["modelo", "area"])
        self.assertAlmostEqual(g.loc[("M1", "MT"), "acuracia"], 0.5)
        self.assertAlmostEqual(g.loc[("M1", "CN"), "acuracia"], 1.0)


@unittest.skipUnless(TEM_PANDAS, "pandas não instalado")
class TestAnswerStabilityRate(unittest.TestCase):
    def _df(self, linhas):
        # (modelo, questao_id, letra_escolhida) — uma linha por execução
        return pd.DataFrame(linhas, columns=["modelo", "questao_id", "letra_escolhida"])

    def test_todas_iguais_e_estavel(self):
        df = self._df([("M", 1, "A"), ("M", 1, "A"), ("M", 1, "A")])
        asr = es.answer_stability_rate(df).set_index("modelo")
        self.assertAlmostEqual(asr.loc["M", "asr"], 1.0)
        self.assertAlmostEqual(asr.loc["M", "adr"], 0.0)

    def test_uma_diferente_nao_e_estavel(self):
        df = self._df([("M", 1, "A"), ("M", 1, "A"), ("M", 1, "B")])
        asr = es.answer_stability_rate(df).set_index("modelo")
        self.assertAlmostEqual(asr.loc["M", "asr"], 0.0)

    def test_null_conta_como_categoria(self):
        # responder e depois não responder NÃO é estável (distinto de só-A).
        df = self._df([("M", 1, "C"), ("M", 1, None)])
        asr = es.answer_stability_rate(df).set_index("modelo")
        self.assertAlmostEqual(asr.loc["M", "asr"], 0.0)

    def test_questao_com_uma_execucao_e_ignorada(self):
        # q3 tem 1 só execução: não entra no denominador (n_exec >= 2).
        df = self._df([
            ("M", 1, "A"), ("M", 1, "A"),   # estável
            ("M", 2, "A"), ("M", 2, "B"),   # instável
            ("M", 3, "A"),                  # ignorada
        ])
        asr = es.answer_stability_rate(df).set_index("modelo")
        self.assertEqual(asr.loc["M", "n_questoes"], 2)
        self.assertAlmostEqual(asr.loc["M", "asr"], 0.5)
        self.assertAlmostEqual(asr.loc["M", "adr"], 0.5)


if __name__ == "__main__":
    unittest.main()
