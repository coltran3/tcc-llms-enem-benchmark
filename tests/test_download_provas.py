"""Escolha do caderno acessível por época e resolução de URL (sem rede)."""
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

import download_provas as dp  # noqa: E402

OVERRIDES = dp.carregar_overrides(RAIZ / "scripts" / "overrides_urls.json")


def _nome(ano, tipo, dia):
    return dp.resolver_url(ano, tipo, dia, OVERRIDES).rsplit("/", 1)[-1]


class TestCadernoPorEpoca(unittest.TestCase):
    def test_2016_usa_ledor_branco_cinza(self):
        self.assertEqual(_nome(2016, "prova", 1), "2016_PV_impresso_D1_CD3_ledor.pdf")
        self.assertEqual(_nome(2016, "prova", 2), "2016_PV_impresso_D2_CD6_ledor.pdf")
        self.assertEqual(dp.cor_do_caderno(2016, 1, "x/a.pdf"), "branco")
        self.assertEqual(dp.cor_do_caderno(2016, 2, "x/a.pdf"), "cinza")

    def test_2017_a_2024_usa_o_proprio_laranja(self):
        self.assertEqual(_nome(2017, "prova", 1), "2017_PV_impresso_D1_CD9.pdf")
        self.assertEqual(_nome(2024, "prova", 2), "2024_PV_impresso_D2_CD11.pdf")
        self.assertEqual(_nome(2024, "gabarito", 2), "2024_GB_impresso_D2_CD11.pdf")

    def test_2025_prova_ledor_gabarito_sem_sufixo(self):
        # Em 2025 as descrições saíram do CD9/CD11 e ficaram só no PDF _ledor.
        self.assertEqual(_nome(2025, "prova", 1), "2025_PV_impresso_D1_CD9_ledor.pdf")
        self.assertEqual(_nome(2025, "gabarito", 1), "2025_GB_impresso_D1_CD9.pdf")

    def test_antes_de_2016_nao_tem_caderno_acessivel(self):
        with self.assertRaises(ValueError):
            dp.caderno_acessivel(2015)


class TestCoerenciaProvaGabarito(unittest.TestCase):
    def test_recorte_resolve_sem_erro_e_com_cores_casadas(self):
        # montar_arquivos descarta o gabarito se a cor diverge da prova; aqui nenhum pode cair.
        arquivos, erros = dp.montar_arquivos(dp.ANOS_CORPUS, dp.TIPOS, OVERRIDES)
        self.assertEqual(erros, [])
        self.assertEqual(len(arquivos), len(dp.ANOS_CORPUS) * len(dp.TIPOS) * len(dp.DIAS))


if __name__ == "__main__":
    unittest.main()
