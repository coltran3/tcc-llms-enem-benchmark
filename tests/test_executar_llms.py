"""Funções puras do orquestrador: extração da letra e montagem do prompt
(testáveis sem rede nem banco)."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import executar_llms as ex  # noqa: E402


class TestExtrairLetra(unittest.TestCase):
    def test_ancora_resposta(self):
        letra, cadeia = ex.extrair_letra("Penso assim e assado.\nRESPOSTA: C")
        self.assertEqual(letra, "C")
        self.assertEqual(cadeia, "Penso assim e assado.")

    def test_ancora_com_parenteses_e_minuscula(self):
        self.assertEqual(ex.extrair_letra("resposta: (b)")[0], "B")

    def test_ultima_ocorrencia_vence(self):
        # uma cadeia pode mencionar "RESPOSTA: A" no meio; a final é a que conta.
        self.assertEqual(ex.extrair_letra("RESPOSTA: A ... reconsiderando\nRESPOSTA: D")[0], "D")

    def test_fallback_alternativa(self):
        self.assertEqual(ex.extrair_letra("Logo, a ALTERNATIVA E é a correta.")[0], "E")

    def test_fallback_letra_isolada_na_ultima_linha(self):
        letra, cadeia = ex.extrair_letra("raciocínio aqui\nC")
        self.assertEqual(letra, "C")
        self.assertEqual(cadeia, "raciocínio aqui")

    def test_sem_letra(self):
        self.assertEqual(ex.extrair_letra("não sei responder"), (None, "não sei responder"))

    def test_texto_vazio(self):
        self.assertEqual(ex.extrair_letra(""), (None, ""))

    def test_letra_invalida_ignorada(self):
        self.assertIsNone(ex.extrair_letra("RESPOSTA: F")[0])


class TestCarregarTemplate(unittest.TestCase):
    def _escrever(self, texto):
        tmp = Path(tempfile.mkdtemp()) / "tpl.txt"
        tmp.write_text(texto, encoding="utf-8")
        return tmp

    def test_separa_secoes_e_ignora_comentarios(self):
        tpl = self._escrever("# comentário ignorado\n[SYSTEM]\nvocê é X\n[USER]\nquestão {ano}\n")
        sis, usr = ex.carregar_template(tpl)
        self.assertEqual(sis, "você é X")
        self.assertEqual(usr, "questão {ano}")

    def test_secao_faltando_levanta(self):
        tpl = self._escrever("[USER]\nsó o user\n")
        with self.assertRaises(ValueError):
            ex.carregar_template(tpl)


class TestMontarMensagens(unittest.TestCase):
    def test_substitui_placeholders(self):
        q = {"ano": 2025, "area_nome": "Matemática", "enunciado": "Quanto é 2+2?"}
        alts = {"A": "3", "B": "4", "C": "5", "D": "6", "E": "7"}
        msgs = ex.montar_mensagens("sistema", "ENEM {ano} {area}: {enunciado} -> {alt_b}", q, alts)
        self.assertEqual(msgs[0], {"role": "system", "content": "sistema"})
        self.assertEqual(msgs[1]["content"], "ENEM 2025 Matemática: Quanto é 2+2? -> 4")

    def test_preserva_chaves_do_enunciado(self):
        # enunciados de ENEM têm chaves { } (conjuntos/LaTeX); replace literal não
        # pode quebrar nelas como str.format quebraria.
        q = {"ano": 2025, "area_nome": "MT", "enunciado": "Seja A = {1, 2, 3} o conjunto."}
        msgs = ex.montar_mensagens("s", "{enunciado}", q, {})
        self.assertIn("{1, 2, 3}", msgs[1]["content"])

    def test_alternativa_ausente_vira_vazio(self):
        q = {"ano": 2025, "area_nome": "MT", "enunciado": "x"}
        msgs = ex.montar_mensagens("s", "[{alt_e}]", q, {"A": "a"})
        self.assertEqual(msgs[1]["content"], "[]")


if __name__ == "__main__":
    unittest.main()
