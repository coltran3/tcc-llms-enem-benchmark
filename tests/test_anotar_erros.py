"""Funções puras da interface de anotação: ordem dos itens e validação do POST."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import anotar_erros as ae  # noqa: E402


class TestOrdem(unittest.TestCase):
    def test_ano_area_numero(self):
        itens = [{"ano": 2019, "area_codigo": "LC", "numero": 5, "execucao_id": 1},
                 {"ano": 2018, "area_codigo": "MT", "numero": 170, "execucao_id": 2},
                 {"ano": 2018, "area_codigo": "CH", "numero": 50, "execucao_id": 3},
                 {"ano": 2018, "area_codigo": "CH", "numero": 50, "execucao_id": 0}]
        self.assertEqual([u["execucao_id"] for u in sorted(itens, key=ae.chave_ordem)],
                         [0, 3, 2, 1])


class TestValidar(unittest.TestCase):
    def test_campos_validos(self):
        campos = ae.validar_anotacao({"execucao_id": "7", "categoria": "logica",
                                      "trecho": "  x = 3 ", "observacao": "",
                                      "aberta_em": "2026-11-26T12:00:00.000Z"}, {7})
        self.assertEqual(campos[:4], (7, "logica", "x = 3", None))
        self.assertEqual(campos[4].utcoffset().total_seconds(), 0)

    def test_rejeita_item_fora_do_modo_e_categoria_invalida(self):
        with self.assertRaises(ValueError):
            ae.validar_anotacao({"execucao_id": 8, "categoria": "logica"}, {7})
        with self.assertRaises(ValueError):
            ae.validar_anotacao({"execucao_id": 7, "categoria": "outra"}, {7})
        with self.assertRaises(ValueError):
            ae.validar_anotacao({"categoria": "logica"}, {7})

    def test_data_de_abertura_invalida_vira_none(self):
        self.assertIsNone(ae.validar_anotacao({"execucao_id": 7, "categoria": "factual",
                                               "aberta_em": "ontem"}, {7})[4])


if __name__ == "__main__":
    unittest.main()
