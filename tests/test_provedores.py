"""Camada de provedores: indisponibilidade e o contrato por string entre o seed
do schema e o registro de adaptadores."""
import os
import re
import sys
import unittest
from pathlib import Path

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

from provedores import PROVEDORES, motivo_indisponivel  # noqa: E402

# Provedores semeados no schema mas conscientemente SEM adaptador ainda (ADR-006).
DIFERIDOS = {"Anthropic"}


def _provedores_semeados() -> list:
    """Extrai os valores de modelo.provedor do seed em db/schema.sql."""
    txt = (RAIZ / "db" / "schema.sql").read_text(encoding="utf-8")
    m = re.search(r"INSERT\s+INTO\s+modelo\b.*?VALUES(.*?);", txt, re.S | re.I)
    assert m, "seed de modelo não encontrado em db/schema.sql"
    # cada linha de valores é ('nome', 'provedor', ...); captura o 2º literal.
    return re.findall(r"\(\s*'[^']*'\s*,\s*'([^']*)'", m.group(1))


class TestContratoSeedRegistro(unittest.TestCase):
    def test_todo_provedor_semeado_tem_adaptador_ou_e_diferido(self):
        # Fecha o drift BD<->registro: um typo num dos lados falharia só em runtime.
        for prov in _provedores_semeados():
            with self.subTest(provedor=prov):
                self.assertTrue(
                    prov in PROVEDORES or prov in DIFERIDOS,
                    f"provedor semeado '{prov}' não está em PROVEDORES nem é diferido",
                )

    def test_todo_adaptador_registrado_esta_semeado(self):
        semeados = set(_provedores_semeados())
        for prov in PROVEDORES:
            with self.subTest(provedor=prov):
                self.assertIn(prov, semeados, f"adaptador '{prov}' sem modelo no seed")

    def test_seed_tem_os_seis_modelos(self):
        self.assertEqual(len(_provedores_semeados()), 6)


class TestMotivoIndisponivel(unittest.TestCase):
    def test_provedor_desconhecido(self):
        motivo = motivo_indisponivel("Inexistente")
        self.assertIsNotNone(motivo)
        self.assertIn("não implementado", motivo)

    def test_chave_ausente(self):
        # OpenAI tem adaptador; sem a env da chave, fica indisponível por isso.
        env = "OPENAI_API_KEY"
        anterior = os.environ.pop(env, None)
        try:
            motivo = motivo_indisponivel("OpenAI")
            self.assertIsNotNone(motivo)
            self.assertIn(env, motivo)
        finally:
            if anterior is not None:
                os.environ[env] = anterior

    def test_disponivel_com_chave(self):
        env = "OPENAI_API_KEY"
        anterior = os.environ.get(env)
        os.environ[env] = "sk-teste"
        try:
            self.assertIsNone(motivo_indisponivel("OpenAI"))
        finally:
            if anterior is None:
                os.environ.pop(env, None)
            else:
                os.environ[env] = anterior


if __name__ == "__main__":
    unittest.main()
