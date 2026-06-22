"""Resolução de inclusão no corpus durante uma revisão manual."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import carregar_bd as cb  # noqa: E402


def _questao(incluida=True, motivo=None):
    """Mínimo que _resolver_inclusao lê do dict do parser."""
    return {"incluida_corpus": incluida, "motivo_exclusao": motivo}


class TestResolverInclusao(unittest.TestCase):
    def test_revisao_vazia_em_questao_incluida_mantem_incluida(self):
        # "confirmada OK" (só observação) sobre item íntegro -> segue no corpus.
        incluida, motivo = cb._resolver_inclusao({"observacao": "ok"}, _questao(True))
        self.assertTrue(incluida)
        self.assertIsNone(motivo)

    def test_revisao_vazia_nao_forca_questao_excluida_ao_corpus(self):
        # Footgun: revisão sem conteúdo NÃO deve reincluir questão excluída por
        # outro motivo; herda o veredito do parser.
        incluida, motivo = cb._resolver_inclusao(
            {"observacao": "confirmada"}, _questao(False, "alternativas não textuais (4/5)"))
        self.assertFalse(incluida)
        self.assertEqual(motivo, "alternativas não textuais (4/5)")

    def test_reinclusao_explicita_vence(self):
        incluida, motivo = cb._resolver_inclusao(
            {"incluida_corpus": True}, _questao(False, "depende de elemento visual"))
        self.assertTrue(incluida)
        self.assertIsNone(motivo)

    def test_exclusao_explicita_com_motivo_proprio(self):
        incluida, motivo = cb._resolver_inclusao(
            {"incluida_corpus": False, "motivo_exclusao": "fora do escopo"}, _questao(True))
        self.assertFalse(incluida)
        self.assertEqual(motivo, "fora do escopo")

    def test_exclusao_explicita_sem_motivo_usa_generico(self):
        incluida, motivo = cb._resolver_inclusao(
            {"incluida_corpus": False}, _questao(True))
        self.assertFalse(incluida)
        self.assertEqual(motivo, "excluída na revisão manual")


if __name__ == "__main__":
    unittest.main()
