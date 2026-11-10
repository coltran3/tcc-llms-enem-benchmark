"""Escolha do caderno acessível por época, resolução de URL e manifesto (sem rede)."""
import itertools
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


def _baixar_falso(arquivo, destino, sessao, timeout):
    """Substitui o download: grava um PDF falso e devolve (bytes, sha256) como o real."""
    destino.parent.mkdir(parents=True, exist_ok=True)
    destino.write_bytes(dp.PDF_MAGIC + arquivo.url.encode() * 10)
    return dp._hash_arquivo(destino)


class TestManifestoIdempotente(unittest.TestCase):
    """Rodar o download de novo não pode reescrever baixado_em de arquivo que não mudou."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.manifesto = self.out / "manifest.json"
        # Relógio que avança a cada chamada: sem a correção, a 2ª execução mudaria a data.
        relogio = (f"2026-01-01T00:00:{s:02d}+00:00" for s in itertools.count())
        for alvo, novo in (("baixar", _baixar_falso), ("_agora", lambda: next(relogio))):
            p = mock.patch.object(dp, alvo, side_effect=novo)
            p.start()
            self.addCleanup(p.stop)

    def _rodar(self, *extra):
        argv = ["--years", "2024", "--kinds", "prova", "--out", str(self.out),
                "--overrides", str(self.out / "sem_overrides.json"), *extra]
        with self.assertLogs("download_provas", level="INFO"):
            self.assertEqual(dp.main(argv), 0)
        return dp.ler_json(self.manifesto)

    def test_duas_execucoes_nao_geram_diff_no_manifesto(self):
        primeiro = self._rodar()
        bytes_antes = self.manifesto.read_bytes()
        self.assertEqual(dp.baixar.call_count, 2)

        segundo = self._rodar()
        self.assertEqual(dp.baixar.call_count, 2)  # nada rebaixado
        self.assertEqual(self.manifesto.read_bytes(), bytes_antes)
        self.assertEqual(segundo, primeiro)

    def test_overwrite_atualiza_baixado_em(self):
        primeiro = self._rodar()
        segundo = self._rodar("--overwrite")
        self.assertEqual(dp.baixar.call_count, 4)
        for chave, entrada in segundo.items():
            self.assertEqual(entrada["sha256"], primeiro[chave]["sha256"])
            self.assertGreater(entrada["baixado_em"], primeiro[chave]["baixado_em"])

    def test_arquivo_sem_entrada_no_manifesto_ganha_data(self):
        self._rodar()
        self.manifesto.unlink()  # arquivos ficam, manifesto some
        reconstruido = self._rodar()
        self.assertEqual(dp.baixar.call_count, 2)
        self.assertTrue(all(e["baixado_em"] for e in reconstruido.values()))


if __name__ == "__main__":
    unittest.main()
