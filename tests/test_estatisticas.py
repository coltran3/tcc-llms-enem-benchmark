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

try:
    import statsmodels  # noqa: F401
    TEM_STATSMODELS = TEM_PANDAS
except ImportError:
    TEM_STATSMODELS = False


def _long(acertos_por_modelo, areas=None):
    """Long frame sintético a partir de {modelo: [nº de acertos (0..5) por questão]}."""
    linhas = []
    for modelo, acertos in acertos_por_modelo.items():
        for q, k in enumerate(acertos):
            area = areas[q] if areas else "MT"
            for r in range(5):
                linhas.append((q, modelo, area, r + 1, r < k))
    return pd.DataFrame(linhas, columns=["questao_id", "modelo", "area",
                                         "numero_execucao", "acerto"])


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


@unittest.skipUnless(TEM_PANDAS, "pandas não instalado")
class TestEntropia(unittest.TestCase):
    def _df(self, respostas, area="MT"):
        # {modelo: [letras das 5 execuções, por questão]}; "-" = sem letra válida
        linhas = [(q, m, area, r + 1, None if letra == "-" else letra)
                  for m, questoes in respostas.items()
                  for q, letras in enumerate(questoes)
                  for r, letra in enumerate(letras)]
        return pd.DataFrame(linhas, columns=["questao_id", "modelo", "area",
                                             "numero_execucao", "letra_escolhida"])

    def test_valores_por_padrao(self):
        df = self._df({"M": ["AAAAA", "AAAAB", "AAABB", "ABCDE"]})
        q = es.dispersao_por_questao(df).set_index("questao_id")
        self.assertEqual(list(q["padrao"]), ["5", "4-1", "3-2", "1-1-1-1-1"])
        self.assertEqual(q.loc[0, "entropia"], 0.0)
        self.assertAlmostEqual(q.loc[1, "entropia"], 0.7219 / 2.3219, places=4)
        self.assertAlmostEqual(q.loc[2, "entropia"], 0.9710 / 2.3219, places=4)
        self.assertAlmostEqual(q.loc[3, "entropia"], 1.0)

    def test_sem_letra_e_categoria_propria(self):
        df = self._df({"M": ["AAAA-", "ABCD-"]})
        q = es.dispersao_por_questao(df).set_index("questao_id")
        self.assertEqual(q.loc[0, "padrao"], "4-1")
        self.assertAlmostEqual(q.loc[1, "entropia"], 1.0)

    def test_media_geral_e_entre_instaveis(self):
        df = self._df({"M": ["AAAAA", "AAAAA", "AAAAA", "ABCDE"], "N": ["AAAAA"] * 4})
        e = es.entropia_respostas(df).set_index("modelo")
        self.assertAlmostEqual(e.loc["M", "entropia_media"], 0.25)
        self.assertEqual(e.loc["M", "n_instaveis"], 1)
        self.assertAlmostEqual(e.loc["M", "entropia_media_instaveis"], 1.0)
        self.assertEqual(e.loc["N", "n_instaveis"], 0)
        self.assertTrue(pd.isna(e.loc["N", "entropia_media_instaveis"]))

    def test_padroes_ordenados_pela_entropia(self):
        df = self._df({"M": ["ABCDE", "AAABB", "AAAAA", "AAAAB", "BBBBA"]})
        t = es.padroes_resposta(df)
        self.assertEqual(list(t.columns), ["modelo", "5", "4-1", "3-2", "1-1-1-1-1"])
        self.assertEqual(t.loc[0, "4-1"], 2)

    def test_bootstrap_pontual_e_intervalo(self):
        df = self._df({"M": ["AAAAA"] * 6 + ["AAAAB"] * 3 + ["ABCDE"], "N": ["AAAAA"] * 10})
        b = es.bootstrap_consistencia(df, replicas=500).set_index(["modelo", "metrica"])
        h41 = 0.7219 / 2.3219
        self.assertAlmostEqual(b.loc[("M", "asr"), "valor"], 0.6)
        self.assertAlmostEqual(b.loc[("M", "adr"), "valor"], 0.4)
        self.assertAlmostEqual(b.loc[("M", "entropia_media"), "valor"], (3 * h41 + 1) / 10, places=4)
        self.assertAlmostEqual(b.loc[("M", "entropia_media_instaveis"), "valor"],
                               (3 * h41 + 1) / 4, places=4)
        self.assertEqual(b.loc[("M", "entropia_media_instaveis"), "n_questoes"], 4)
        for metrica in ("asr", "adr", "entropia_media", "entropia_media_instaveis"):
            r = b.loc[("M", metrica)]
            self.assertLessEqual(r["ic95_inf"], r["valor"])
            self.assertGreaterEqual(r["ic95_sup"], r["valor"])
        # o ADR é o complemento do ASR também no intervalo
        self.assertAlmostEqual(b.loc[("M", "adr"), "ic95_inf"], 1 - b.loc[("M", "asr"), "ic95_sup"])
        # modelo sem questão instável: intervalo degenerado e média condicional indefinida
        self.assertEqual(b.loc[("N", "asr"), "ic95_inf"], 1.0)
        self.assertTrue(pd.isna(b.loc[("N", "entropia_media_instaveis"), "ic95_inf"]))

    def test_bootstrap_sorteia_as_mesmas_questoes_da_acuracia(self):
        # M acerta (5/5) exatamente nas questões estáveis: acurácia média = ASR.
        df = self._df({"M": ["AAAAA"] * 6 + ["BCDEB"] * 4})
        df["acerto"] = df["letra_escolhida"].eq("A")
        acc, _ = es.bootstrap_acuracia(df, replicas=300)
        con = es.bootstrap_consistencia(df, replicas=300).set_index("metrica")
        self.assertAlmostEqual(acc.loc[0, "ic95_inf"], con.loc["asr", "ic95_inf"])
        self.assertAlmostEqual(acc.loc[0, "ic95_sup"], con.loc["asr", "ic95_sup"])

    def test_bootstrap_exige_coleta_completa(self):
        df = self._df({"M": ["AAAAA", "AAAA"]})
        with self.assertRaises(ValueError):
            es.bootstrap_consistencia(df, replicas=10)

    def test_bootstrap_por_grupo(self):
        df = pd.concat([self._df({"M": ["AAAAA", "AAAAB"]}, area="MT"),
                        self._df({"M": ["AAAAA", "AAAAA"]}, area="CN").assign(
                            questao_id=lambda d: d["questao_id"] + 10)])
        g = es.bootstrap_consistencia_por_grupo(df, "area", replicas=50)
        g = g.set_index(["area", "metrica"])
        self.assertAlmostEqual(g.loc[("MT", "asr"), "valor"], 0.5)
        self.assertAlmostEqual(g.loc[("CN", "asr"), "valor"], 1.0)


@unittest.skipUnless(TEM_PANDAS, "pandas não instalado")
class TestMatrizPorQuestao(unittest.TestCase):
    def test_maioria_exige_tres_de_cinco(self):
        bin_ = es.acerto_maioria(_long({"M": [0, 2, 3, 5]}))
        self.assertEqual(list(bin_["M"]), [False, False, True, True])

    def test_par_incompleto_levanta(self):
        df = _long({"A": [5, 5], "B": [5, 5]})
        # tira uma execução de B na questão 1
        df = df.drop(df[(df.modelo == "B") & (df.questao_id == 1)].index[0])
        with self.assertRaises(ValueError):
            es.acertos_por_questao(df)

    def test_questao_ausente_em_um_modelo_levanta(self):
        df = _long({"A": [5, 5], "B": [5, 5]})
        df = df[~((df.modelo == "B") & (df.questao_id == 1))]
        with self.assertRaises(ValueError):
            es.acertos_por_questao(df)


@unittest.skipUnless(TEM_PANDAS, "pandas não instalado")
class TestBootstrap(unittest.TestCase):
    def test_pontual_e_a_media_das_execucoes(self):
        # A: (5+2+0+3)/20 = 0.5 ; B: (1+1+1+1)/20 = 0.2
        por_modelo, por_par = es.bootstrap_acuracia(
            _long({"A": [5, 2, 0, 3], "B": [1, 1, 1, 1]}), replicas=200)
        m = por_modelo.set_index("modelo")
        self.assertAlmostEqual(m.loc["A", "acuracia_media_execucoes"], 0.5)
        self.assertAlmostEqual(m.loc["B", "acuracia_media_execucoes"], 0.2)
        self.assertLessEqual(m.loc["A", "ic95_inf"], 0.5)
        self.assertGreaterEqual(m.loc["A", "ic95_sup"], 0.5)
        # B é constante entre questões: qualquer reamostra dá 0.2
        self.assertAlmostEqual(m.loc["B", "ic95_inf"], 0.2)
        self.assertAlmostEqual(m.loc["B", "ic95_sup"], 0.2)
        self.assertEqual((por_par.loc[0, "modelo_a"], por_par.loc[0, "modelo_b"]), ("A", "B"))
        self.assertAlmostEqual(por_par.loc[0, "diferenca_media_execucoes"], 0.3)

    def test_diferenca_e_pareada(self):
        # B = A − 1 acerto em toda questão: a diferença é 0.2 em qualquer réplica.
        # Sem pareamento (sorteios independentes por modelo) o intervalo teria largura.
        por_modelo, por_par = es.bootstrap_acuracia(
            _long({"A": [5, 1, 3, 2, 4, 1], "B": [4, 0, 2, 1, 3, 0]}), replicas=500)
        self.assertAlmostEqual(por_par.loc[0, "ic95_inf"], 0.2)
        self.assertAlmostEqual(por_par.loc[0, "ic95_sup"], 0.2)
        a = por_modelo.set_index("modelo").loc["A"]
        self.assertLess(a["ic95_inf"], a["ic95_sup"])

    def test_estratificado_por_area(self):
        # Constante dentro de cada área (LC tudo certo, MT tudo errado): com a
        # composição por área preservada, toda réplica dá exatamente 0.5.
        por_modelo, _ = es.bootstrap_acuracia(
            _long({"A": [5, 5, 5, 0, 0, 0]}, areas=["LC"] * 3 + ["MT"] * 3), replicas=500)
        self.assertAlmostEqual(por_modelo.loc[0, "ic95_inf"], 0.5)
        self.assertAlmostEqual(por_modelo.loc[0, "ic95_sup"], 0.5)

    def test_por_grupo_restringe_as_questoes_do_grupo(self):
        # LC: A acerta (5+3)/10 = 0.8 ; MT: (0+0+1)/15
        df = _long({"A": [5, 3, 0, 0, 1], "B": [1, 1, 2, 2, 2]},
                   areas=["LC"] * 2 + ["MT"] * 3)
        r = es.bootstrap_acuracia_por_grupo(df, "area", replicas=200)
        r = r.set_index(["area", "modelo"])
        self.assertAlmostEqual(r.loc[("LC", "A"), "acuracia_media_execucoes"], 0.8)
        self.assertAlmostEqual(r.loc[("MT", "A"), "acuracia_media_execucoes"], 1 / 15)
        self.assertEqual(r.loc[("LC", "A"), "n_questoes"], 2)
        self.assertEqual(r.loc[("MT", "B"), "n_questoes"], 3)
        # B é constante dentro de cada área
        self.assertAlmostEqual(r.loc[("MT", "B"), "ic95_inf"], 0.4)
        self.assertAlmostEqual(r.loc[("MT", "B"), "ic95_sup"], 0.4)

    def test_semente_reproduz(self):
        df = _long({"A": [5, 1, 3, 2, 4, 0], "B": [0, 5, 2, 2, 1, 3]})
        a1, p1 = es.bootstrap_acuracia(df, replicas=300)
        a2, p2 = es.bootstrap_acuracia(df, replicas=300)
        pd.testing.assert_frame_equal(a1, a2)
        pd.testing.assert_frame_equal(p1, p2)
        a3, _ = es.bootstrap_acuracia(df, replicas=300, semente=1)
        self.assertFalse(a1[["ic95_inf", "ic95_sup"]].equals(a3[["ic95_inf", "ic95_sup"]]))


@unittest.skipUnless(TEM_STATSMODELS, "pandas/statsmodels não instalados")
class TestCochranQ(unittest.TestCase):
    def test_valor_conhecido(self):
        # Linhas (A,B,C): 4×(1,1,0), 3×(1,0,0), 2×(1,1,1), 1×(0,0,0).
        # Colunas somam 9, 6, 2; linhas somam 2,2,2,2,1,1,1,3,3,0.
        # Q = (k−1)(kΣC² − N²)/(kN − ΣR²) = 2(3·121 − 289)/(51 − 37) = 148/14.
        a = [5] * 9 + [0]
        b = [5] * 4 + [0] * 3 + [5] * 2 + [0]
        c = [0] * 7 + [5] * 2 + [0]
        r = es.cochran_q(_long({"A": a, "B": b, "C": c})).iloc[0]
        self.assertAlmostEqual(r["q"], 148 / 14)
        self.assertEqual(r["gl"], 2)
        self.assertEqual(r["n_questoes"], 10)
        # qui-quadrado com 2 gl: p = exp(−Q/2)
        import math
        self.assertAlmostEqual(r["p_valor"], math.exp(-148 / 28))


@unittest.skipUnless(TEM_STATSMODELS, "pandas/statsmodels não instalados")
class TestMcNemarHolm(unittest.TestCase):
    def test_exato_binomial_e_discordantes(self):
        # 8 questões só A acerta, 1 só B, 3 ambos, 2 nenhum → b=8, c=1.
        # Binomial bilateral: 2·P(X ≤ 1 | n=9, p=½) = 2·10/512.
        a = [5] * 8 + [0] + [5] * 3 + [0] * 2
        b = [0] * 8 + [5] + [5] * 3 + [0] * 2
        r = es.mcnemar_holm(_long({"A": a, "B": b})).iloc[0]
        self.assertEqual((r["modelo_a"], r["modelo_b"]), ("A", "B"))
        self.assertEqual((r["so_a"], r["so_b"]), (8, 1))
        self.assertAlmostEqual(r["p_valor"], 20 / 512)
        self.assertAlmostEqual(r["p_holm"], 20 / 512)  # um só par: Holm não altera
        self.assertTrue(r["significativo"])
        self.assertAlmostEqual(r["acuracia_maioria_a"], 11 / 14)

    def test_usa_o_voto_da_maioria(self):
        # 3/5 e 5/5 são o mesmo acerto; 2/5 é erro. A e B ficam idênticos → p = 1.
        r = es.mcnemar_holm(_long({"A": [3, 5, 2, 0], "B": [5, 3, 0, 2]})).iloc[0]
        self.assertEqual((r["so_a"], r["so_b"]), (0, 0))
        self.assertAlmostEqual(r["p_valor"], 1.0)
        self.assertFalse(r["significativo"])

    def test_holm_sobre_todos_os_pares(self):
        # A > B > C em cadeia: discordantes A×B = 6/0, B×C = 5/0, A×C = 11/0.
        # p = 2·½ⁿ: 1/32, 1/16, 1/1024. Holm (ordenado): 3·p₍₁₎, 2·p₍₂₎, 1·p₍₃₎,
        # com monotonicidade → A×C 3/1024, A×B 2/32, B×C max(1/16, 2/32).
        a = [5] * 11 + [0] * 2
        b = [5] * 5 + [0] * 8
        c = [0] * 13
        res = es.mcnemar_holm(_long({"A": a, "B": b, "C": c}))
        self.assertEqual(len(res), 3)
        r = res.set_index(["modelo_a", "modelo_b"])
        self.assertAlmostEqual(r.loc[("A", "C"), "p_holm"], 3 / 1024)
        self.assertAlmostEqual(r.loc[("A", "B"), "p_holm"], 2 / 32)
        self.assertAlmostEqual(r.loc[("B", "C"), "p_holm"], 1 / 16)
        self.assertEqual(list(r["significativo"]), [False, True, False])  # AB, AC, BC


@unittest.skipUnless(TEM_PANDAS, "pandas não instalado")
class TestQuestoesDificeis(unittest.TestCase):
    def _df(self):
        # q0: todos acertam; q1: A e B erram, C acerta; q2: todos erram
        df = _long({"A": [5, 2, 0], "B": [5, 0, 1], "C": [4, 3, 2]})
        return df.assign(ano=2020, numero=df["questao_id"] + 1)

    def test_distribuicao_por_modelos_que_erram(self):
        res = es.questoes_por_modelos_que_erram(self._df())
        self.assertEqual(dict(zip(res["modelos_erram"], res["n_questoes"])),
                         {0: 1, 1: 0, 2: 1, 3: 1})

    def test_lista_as_erradas_pela_maioria_dos_modelos_da_pior_para_a_melhor(self):
        res = es.questoes_dificeis(self._df())
        self.assertEqual(res["numero"].tolist(), [3, 2])
        self.assertEqual(res["acertos_execucoes"].tolist(), [3, 5])
        self.assertEqual(res["modelos_erram"].tolist(), [3, 2])

    def test_min_modelos_restringe_a_lista(self):
        res = es.questoes_dificeis(self._df(), min_modelos=3)
        self.assertEqual(res["numero"].tolist(), [3])

if __name__ == "__main__":
    unittest.main()
