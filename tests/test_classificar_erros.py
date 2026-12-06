"""Funções puras da categorização de erros: leitura da proposta, montagem do
prompt e sorteio da amostra (testáveis sem rede nem banco)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import classificar_erros as ce  # noqa: E402
from executar_llms import carregar_template  # noqa: E402

RAIZ = Path(__file__).resolve().parent.parent


class TestExtrairProposta(unittest.TestCase):
    def test_json_puro(self):
        p = ce.extrair_proposta('{"trecho": "x = 3", "categoria": "logica", '
                                '"justificativa": "Erro de conta."}')
        self.assertEqual(p, ce.Proposta("logica", "x = 3", "Erro de conta."))

    def test_cerca_de_codigo_e_texto_ao_redor(self):
        p = ce.extrair_proposta('Aqui está:\n```json\n{"trecho": "", '
                                '"categoria": "Semantica", "justificativa": "j"}\n```')
        self.assertEqual(p.categoria, "semantica")

    def test_categoria_fora_da_taxonomia(self):
        self.assertIsNone(ce.extrair_proposta('{"categoria": "outra"}'))

    def test_json_invalido_ou_ausente(self):
        self.assertIsNone(ce.extrair_proposta('{"categoria": "factual",'))
        self.assertIsNone(ce.extrair_proposta("factual"))
        self.assertIsNone(ce.extrair_proposta(""))

    def test_campos_opcionais_nulos(self):
        p = ce.extrair_proposta('{"categoria": "nao_classificavel", "trecho": null}')
        self.assertEqual((p.trecho, p.justificativa), ("", ""))


class TestMontarMensagens(unittest.TestCase):
    def setUp(self):
        self.sis, self.usr = carregar_template(RAIZ / "prompts" / "classificacao_erro.txt")
        self.u = {"ano": 2019, "area_nome": "Matemática", "enunciado": "Seja {x | x > 0}.",
                  "alternativas": {"A": "1", "B": "2", "C": "3", "D": "4"},
                  "letra_correta": "B", "letra_escolhida": "D",
                  "cadeia_raciocinio": "  Somando, dá 4.  "}

    def test_preenche_gabarito_escolhida_e_cadeia(self):
        msgs = ce.montar_mensagens(self.sis, self.usr, self.u)
        corpo = msgs[1]["content"]
        self.assertIn("Gabarito oficial: B", corpo)
        self.assertIn("Alternativa escolhida pelo modelo: D", corpo)
        self.assertIn("<<<\nSomando, dá 4.\n>>>", corpo)
        self.assertIn("{x | x > 0}", corpo)
        self.assertNotIn("{alt_e}", corpo)
        self.assertNotIn("{cadeia}", corpo)

    def test_system_traz_as_quatro_categorias(self):
        for c in ce.CATEGORIAS:
            self.assertIn(c, self.sis)


class TestSortearAmostra(unittest.TestCase):
    def setUp(self):
        self.unidades = ([{"modelo_nome": "A", "execucao_id": i} for i in range(100)]
                         + [{"modelo_nome": "B", "execucao_id": 1000 + i} for i in range(5)])

    def test_cota_igual_e_modelo_pequeno_inteiro(self):
        ids = ce.sortear_amostra(self.unidades, 20, semente=0)
        self.assertEqual(sum(1 for i in ids if i < 1000), 10)
        self.assertEqual(sum(1 for i in ids if i >= 1000), 5)

    def test_reprodutivel_pela_semente(self):
        self.assertEqual(ce.sortear_amostra(self.unidades, 20, 7),
                         ce.sortear_amostra(self.unidades, 20, 7))
        self.assertNotEqual(ce.sortear_amostra(self.unidades, 20, 7),
                            ce.sortear_amostra(self.unidades, 20, 8))


class TestKappa(unittest.TestCase):
    def test_concordancia_perfeita_e_valor_conhecido(self):
        self.assertEqual(ce.kappa_cohen(["a", "b", "a"], ["a", "b", "a"]), 1.0)
        # 20 itens: 7 a/a, 3 a/b, 2 b/a, 8 b/b → p_o = 0,75; p_e = 0,5 → kappa 0,5
        a = ["a"] * 10 + ["b"] * 10
        b = ["a"] * 7 + ["b"] * 3 + ["a"] * 2 + ["b"] * 8
        self.assertAlmostEqual(ce.kappa_cohen(a, b), (0.75 - 0.5) / 0.5)

    def test_casos_indefinidos(self):
        self.assertIsNone(ce.kappa_cohen([], []))
        self.assertIsNone(ce.kappa_cohen(["a"], ["a", "b"]))
        self.assertIsNone(ce.kappa_cohen(["a", "a"], ["a", "a"]))


class TestCusto(unittest.TestCase):
    def test_custo_e_preco_ausente(self):
        aux = {"custo_entrada_por_milhao": 2, "custo_saida_por_milhao": 10}
        self.assertAlmostEqual(ce.custo_usd(aux, 1_000_000, 100_000), 3.0)
        self.assertIsNone(ce.custo_usd({"custo_entrada_por_milhao": None,
                                        "custo_saida_por_milhao": 1}, 1, 1))


if __name__ == "__main__":
    unittest.main()
