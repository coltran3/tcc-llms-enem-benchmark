"""Auditoria de descartes: linhas do CSV montadas a partir do callback do parser."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import auditar_ruido as ar  # noqa: E402
import parse_provas as pp  # noqa: E402


def _grupo():
    return pp.Grupo(2016, 2, "regular",
                    prova={"arquivo": "2016/prova.pdf", "sha256": "abc"})


def _questao(incluida=True):
    return pp.Questao(numero=150, lingua=None, enunciado="", alternativas={},
                      area_codigo="MT", paginas=[], incluida_corpus=incluida)


class TestAuditarGrupo(unittest.TestCase):
    def _auditar(self, descartes, incluida_final=True):
        q = _questao()

        def processar(g, raw, lingua, rev, ao_descartar):
            for ln, motivo, em_questao, base in descartes:
                ao_descartar(ln, motivo, q if em_questao else None, base)
            q.incluida_corpus = incluida_final   # decidido depois da segmentação
            return []

        with mock.patch.object(ar.pp, "processar_grupo", side_effect=processar):
            return ar.auditar_grupo(_grupo(), Path("raw"), "ingles", {})

    def test_fora_bandas_e_campos(self):
        dentro = pp.Linha(3, 0, 40.0, 400.0, 412.0, "ENEM2025ENEM2025")
        rodape = pp.Linha(3, 0, 40.0, 760.0, 772.0, "19")
        linhas = self._auditar([(dentro, "watermark", True, None),
                                (rodape, "numero_banda", True, None)])
        self.assertEqual([d["fora_bandas"] for d in linhas], [False, True])
        d = linhas[0]
        self.assertEqual(set(d), set(ar.CAMPOS))
        self.assertEqual((d["ano"], d["aplicacao"], d["prova_sha256"], d["lingua_corpus"]),
                         (2016, "regular", "abc", "ingles"))
        self.assertEqual((d["area"], d["numero"], d["regra"]), ("MT", 150, "watermark"))

    def test_incluida_lida_depois_do_processamento(self):
        ln = pp.Linha(3, 0, 40.0, 400.0, 412.0, "ENEM2025ENEM2025")
        linhas = self._auditar([(ln, "watermark", True, None)], incluida_final=False)
        self.assertIs(linhas[0]["incluida"], False)

    def test_descarte_no_texto_base(self):
        ln = pp.Linha(3, 0, 40.0, 300.0, 312.0, "5")
        linhas = self._auditar([(ln, "numero_texto_base", False, (136, 137))])
        self.assertEqual((linhas[0]["texto_base"], linhas[0]["area"]), ("136-137", ""))


if __name__ == "__main__":
    unittest.main()
