"""Validação de cobertura do gabarito."""
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import parse_provas as pp  # noqa: E402


def _q(numero, letra_correta, anulada=False):
    """validar_cobertura_gabarito só lê numero/letra_correta/anulada."""
    return SimpleNamespace(numero=numero, letra_correta=letra_correta, anulada=anulada)


class TestValidarCoberturaGabarito(unittest.TestCase):
    def test_gabarito_vazio_sem_avisos(self):
        # Sem gabarito carregado, não há o que validar (não spamma).
        self.assertEqual(pp.validar_cobertura_gabarito([_q(1, None)], {}), [])

    def test_cobertura_completa_sem_avisos(self):
        questoes = [_q(1, "A"), _q(2, "B")]
        gab = {(1, None): "A", (2, None): "B"}
        self.assertEqual(pp.validar_cobertura_gabarito(questoes, gab), [])

    def test_numero_no_gabarito_sem_questao_parseada(self):
        # gabarito tem resposta p/ a 3, que não foi parseada -> sinal de drift.
        questoes = [_q(1, "A")]
        gab = {(1, None): "A", (3, None): "C"}
        avisos = pp.validar_cobertura_gabarito(questoes, gab)
        self.assertTrue(any("[3]" in a and "sem questão parseada" in a for a in avisos))

    def test_questao_sem_resposta_e_nao_anulada(self):
        questoes = [_q(1, "A"), _q(2, None)]
        gab = {(1, None): "A"}
        avisos = pp.validar_cobertura_gabarito(questoes, gab)
        self.assertTrue(any("[2]" in a and "sem resposta" in a for a in avisos))

    def test_anulada_nao_gera_aviso_de_sem_resposta(self):
        questoes = [_q(1, "A"), _q(2, None, anulada=True)]
        gab = {(1, None): "A"}
        avisos = pp.validar_cobertura_gabarito(questoes, gab)
        self.assertFalse(any("sem resposta" in a for a in avisos))


class TestParseGabarito(unittest.TestCase):
    def test_anulada_inline(self):
        gab, anuladas = pp._parse_gabarito_texto("149\nE\n150\nAnulado\n151\nE", None)
        self.assertEqual(anuladas, {150})
        self.assertEqual(gab, {(149, None): "E", (151, None): "E"})

    def test_anulada_em_nota_de_rodape(self):
        # 2020 D2: célula da letra vazia ("*") e a anulação só na nota.
        texto = "93\nD\n94\n95\nD\n* Questão 94 Anulada\n*"
        gab, anuladas = pp._parse_gabarito_texto(texto, None)
        self.assertEqual(anuladas, {94})
        self.assertEqual(gab, {(93, None): "D", (95, None): "D"})

    def test_le_com_duas_letras(self):
        gab, _ = pp._parse_gabarito_texto("1\nB\nC\n6\nA", (1, 5))
        self.assertEqual(gab, {(1, "ingles"): "B", (1, "espanhol"): "C", (6, None): "A"})


def _ln(texto, alt=None, y0=0.0, x0=31.0, pagina=1, coluna=0, altura=12.0):
    return pp.Linha(pagina, coluna, x0, y0, y0 + altura, texto, alt)


class TestParseCorpo(unittest.TestCase):
    ALTS = [("A", "um."), ("B", "dois."), ("C", "três."), ("D", "quatro."), ("E", "cinco.")]

    def test_separadores_de_todas_as_epocas(self):
        for sep in ("\t ", " \t ", "  ", "\t"):
            with self.subTest(sep=repr(sep)):
                corpo = [_ln("Comando da questão")] + [
                    _ln(f"{L}{sep}{t}", L, y0=20 + i * 14) for i, (L, t) in enumerate(self.ALTS)]
                enun, alts = pp._parse_corpo(corpo)
                self.assertEqual(enun, "Comando da questão")
                self.assertEqual(alts, dict(self.ALTS))

    def test_letra_duplicada_nao_sobrescreve(self):
        corpo = [_ln("Comando"), _ln("A\t primeira", "A", y0=20), _ln("A\t", "A", y0=22),
                 _ln("linha", x0=48, y0=32), _ln("B\t b.", "B", y0=46), _ln("B\t", "B", y0=48),
                 _ln("C\t c.", "C", y0=60), _ln("D\t d.", "D", y0=74), _ln("E\t e.", "E", y0=88)]
        _, alts = pp._parse_corpo(corpo)
        self.assertEqual(alts["A"], "primeira linha")
        self.assertEqual(alts["B"], "b.")

    def test_letra_sem_alt_nao_abre_alternativa(self):
        corpo = [_ln("A Minor Bird")] + [
            _ln(f"{L}\t{t}", L, y0=20 + i * 14) for i, (L, t) in enumerate(self.ALTS)]
        enun, alts = pp._parse_corpo(corpo)
        self.assertEqual(enun, "A Minor Bird")
        self.assertEqual(len(alts), 5)

    def test_letra_solta_com_texto_abaixo_e_sequencial(self):
        corpo = [_ln("Comando")]
        for i, (L, t) in enumerate(self.ALTS):
            corpo += [_ln(f"{L}\t", L, y0=20 + i * 30), _ln(t, x0=60, y0=25 + i * 30)]
        _, alts = pp._parse_corpo(corpo)
        self.assertEqual(alts, dict(self.ALTS))

    def test_letra_centrada_em_bloco_nao_atribui(self):
        corpo = [_ln("Comando")]
        for i, (L, t) in enumerate(self.ALTS):
            base = 20 + i * 50
            corpo += [_ln("descrição topo", x0=60, y0=base), _ln(f"{L}", L, y0=base + 10),
                      _ln(t, x0=60, y0=base + 8), _ln("descrição fim", x0=60, y0=base + 20)]
        corpo.sort(key=lambda l: l.ordem)
        _, alts = pp._parse_corpo(corpo)
        self.assertEqual(alts, {})


class TestLeiaute(unittest.TestCase):
    LARGURA = 567.0
    LARGA = (31.0, 535.0)    # (x0, x1) de linha que atravessa o divisor

    def _ordem(self, brutas):
        """Textos na ordem de leitura que o leiaute dá às linhas."""
        lei = pp.leiaute_pagina(brutas, self.LARGURA)
        return [b[3] for b in sorted(brutas, key=lambda b: (lei.posicao(b[0], b[1]), b[1]))]

    def test_duas_colunas_le_esquerda_depois_direita(self):
        brutas = [(31.0, 150.0, 270.0, "esq 1", None), (300.0, 150.0, 535.0, "dir 1", None),
                  (31.0, 165.0, 270.0, "esq 2", None)]
        self.assertEqual(pp.leiaute_pagina(brutas, self.LARGURA).faixas, [])
        self.assertEqual(self._ordem(brutas), ["esq 1", "esq 2", "dir 1"])

    def test_rotulo_de_figura_fica_antes_da_questao_seguinte(self):
        brutas = [(*self.LARGA[:1], 150.0, self.LARGA[1], "Descrição do esquema: texto.", None),
                  (60.0, 200.0, 90.0, "NAD+", None), (420.0, 200.0, 470.0, "Citocromo c", None),
                  (31.0, 260.0, 250.0, "Esse bloqueio aumenta", None),
                  (31.0, 320.0, 100.0, "QUESTÃO 102", None),
                  (*self.LARGA[:1], 335.0, self.LARGA[1], "Os cientistas conseguem", None)]
        self.assertEqual(self._ordem(brutas)[:4],
                         ["Descrição do esquema: texto.", "NAD+", "Citocromo c",
                          "Esse bloqueio aumenta"])

    def test_textos_lado_a_lado_lidos_por_coluna(self):
        prosa = "x" * pp.PROSA_MIN
        brutas = [(31.0, 150.0, 100.0, "QUESTÃO 45", None),
                  (31.0, 170.0, 270.0, f"TEXTO I {prosa}", None),
                  (300.0, 170.0, 535.0, f"TEXTO II {prosa}", None),
                  (31.0, 185.0, 270.0, "fim do I", None), (300.0, 185.0, 535.0, "fim do II", None),
                  (*self.LARGA[:1], 220.0, self.LARGA[1], "Comando", None)]
        self.assertEqual(self._ordem(brutas)[1:],
                         [f"TEXTO I {prosa}", "fim do I", f"TEXTO II {prosa}", "fim do II", "Comando"])


class TestDescartarRotulos(unittest.TestCase):
    def _linhas(self, *depois):
        """Caixa de descrição seguida das linhas (texto, alt, x0, y0) dadas."""
        caixa = [pp.Linha(1, 0, 40.0, 100.0, 112.0, "Descrição do gráfico: barras.", None, 0.0, True),
                 pp.Linha(1, 0, 40.0, 112.0, 124.0, "Valores de 2008 a 2013.", None, 0.0, True)]
        return caixa + [pp.Linha(1, 0, x0, y0, y0 + 10, t, alt) for t, alt, x0, y0 in depois]

    def _restam(self, linhas):
        return [l.texto for l in pp.descartar_rotulos(linhas)][2:]

    def test_rotulos_saem_e_comando_justificado_fica(self):
        linhas = self._linhas(("75", None, 40.0, 140.0), ("Esperança", None, 60.0, 150.0),
                              ("2008", None, 40.0, 170.0), ("2013", None, 200.0, 170.0),
                              ("Essa", None, 40.0, 190.0), ("desregulagem", None, 70.0, 190.0),
                              ("causou, em relação ao", None, 150.0, 190.0),
                              ("funcionamento do motor, um(a)", None, 40.0, 202.0),
                              ("A\talgo.", "A", 40.0, 220.0))
        self.assertEqual(self._restam(linhas), ["Essa", "desregulagem", "causou, em relação ao",
                                                "funcionamento do motor, um(a)", "A\talgo."])

    def test_rotulo_substantivo_nao_e_frase(self):
        linhas = self._linhas(("10 20 30", None, 40.0, 140.0), ("Pontos de amostragem", None, 60.0, 150.0),
                              ("Qual é o ponto mais poluído do rio considerado?", None, 40.0, 170.0))
        self.assertEqual(self._restam(linhas), ["Qual é o ponto mais poluído do rio considerado?"])

    def test_cabecalho_de_texto_e_referencia_encerram(self):
        for fim in ("TEXTO 2", "RODRIGUES, S. Acervo pessoal."):
            with self.subTest(fim=fim):
                linhas = self._linhas(("Sol", None, 40.0, 140.0), (fim, None, 40.0, 160.0),
                                      ("verso curto", None, 40.0, 175.0))
                self.assertEqual(self._restam(linhas), [fim, "verso curto"])


class TestRuido(unittest.TestCase):
    def test_rodape_com_bullet(self):
        self.assertTrue(pp._eh_ruido("–LC • 1º DIA • CADERNO 9 • LARANJA–", 741.0))

    def test_rodape_com_barra(self):
        self.assertTrue(pp._eh_ruido("MT - 2° dia | Caderno 11 - LARANJA - Página 19", 757.0))

    def test_lista_com_marcador_nao_e_rodape(self):
        self.assertFalse(pp._eh_ruido("•\t engenheiro 1: 4 dias, numa jornada de 5 horas e meia por dia;", 614.0))

    def test_titulo_de_area_inteiro_e_quebrado(self):
        for t in ("LINGUAGENS, CÓDIGOS E SUAS TECNOLOGIAS E REDAÇÃO",
                  "CIÊNCIAS HUMANAS E SUAS TECNOLOGIAS", "E SUAS TECNOLOGIAS"):
            self.assertTrue(pp._eh_ruido(t, 400.0), t)
        self.assertFalse(pp._eh_ruido("Matemática", 400.0))

    def test_numero_de_pagina(self):
        self.assertTrue(pp._eh_ruido("4 ", 753.3))
        self.assertTrue(pp._eh_ruido("6", 740.4, pagina=6))
        self.assertFalse(pp._eh_ruido("6", 740.4, pagina=7))
        self.assertFalse(pp._eh_ruido("6", 400.0, pagina=6))

    def test_numero_no_topo_so_acima_do_cabecalho(self):
        self.assertTrue(pp._eh_ruido("11", 42.2))
        self.assertFalse(pp._eh_ruido("105", 102.0))

    def test_motivo_nomeia_a_regra(self):
        casos = [
            ("  ", 400.0, None, "vazia"),
            ("*0123ABC*", 30.0, None, "barcode"),
            ("ENEM2025ENEM2025", 400.0, None, "watermark"),
            ("MT - 2° dia | Caderno 11 - LARANJA - Página 19", 757.0, None, "rodape_institucional"),
            ("CIÊNCIAS HUMANAS E SUAS TECNOLOGIAS", 400.0, None, "titulo_area"),
            ("11", 42.2, None, "numero_banda"),
            ("6", 740.4, 6, "num_pagina_pre_rodape"),
            ("Matemática", 400.0, None, None),
        ]
        for texto, y0, pagina, esperado in casos:
            self.assertEqual(pp._motivo_ruido(texto, y0, pagina), esperado, texto)
            self.assertEqual(pp._eh_ruido(texto, y0, pagina), esperado is not None, texto)


class TestDescartes(unittest.TestCase):
    """O callback ao_descartar só observa: o parse sai igual com ou sem ele."""
    FAIXAS = [("MT", 136, 180)]

    def _linhas(self):
        return [
            _ln("Texto para as questões de 136 a 137", y0=200.0),
            _ln("O texto-base.", y0=212.0),
            _ln("5", y0=224.0),                      # nº de linha na margem do texto-base
            _ln("Questão 136", y0=300.0),
            _ln("Enunciado.", y0=312.0),
            _ln("Questões de 136 a 180", y0=324.0),  # cabeçalho de faixa no corpo
            _ln("ENEM2025ENEM2025", y0=336.0),
            _ln("Fim do enunciado.", y0=348.0),
        ]

    def test_registra_motivo_questao_e_texto_base(self):
        descartes = []
        qs = pp.segmentar(self._linhas(), self.FAIXAS, None,
                          lambda ln, motivo, q, base: descartes.append(
                              (ln.texto, motivo, q.numero if q else None, base)))
        self.assertEqual(descartes, [
            ("5", "numero_texto_base", None, (136, 137)),
            ("Questões de 136 a 180", "header_range", 136, None),
            ("ENEM2025ENEM2025", "watermark", 136, None),
        ])
        self.assertEqual(len(qs), 1)

    def test_callback_nao_altera_o_parse(self):
        sem = pp.segmentar(self._linhas(), self.FAIXAS, None)
        com = pp.segmentar(self._linhas(), self.FAIXAS, None, lambda *a: None)
        self.assertEqual([(q.numero, q.enunciado) for q in sem],
                         [(q.numero, q.enunciado) for q in com])
        self.assertIn("O texto-base.", sem[0].enunciado)
        self.assertNotIn("ENEM2025", sem[0].enunciado)


ALTS_OK = {L: L.lower() for L in pp.LETRAS}


def _questao(enunciado="Comando", alternativas=None, tem_imagem=False):
    return pp.Questao(numero=1, lingua=None, enunciado=enunciado,
                      alternativas=dict(ALTS_OK if alternativas is None else alternativas),
                      area_codigo="MT", paginas=[1], tem_imagem=tem_imagem, letra_correta="A")


class TestDescricao(unittest.TestCase):
    def test_bloco_no_enunciado_ou_alternativa(self):
        for enun, alts in (("Descrição do gráfico: barras crescentes. Qual?", None),
                           ("Comando", {**ALTS_OK, "C": "Descrição da figura 2: um cubo."})):
            with self.subTest(enun=enun):
                q = _questao(enun, alts)
                pp.marcar_descricoes([q])
                self.assertTrue(q.depende_descricao)

    def test_prosa_nao_conta(self):
        for enun in ("A descrição do espaço, como em: “Nesta sala”.",
                     "Pela descrição da paisagem, o texto conclui algo."):
            with self.subTest(enun=enun):
                q = _questao(enun)
                pp.marcar_descricoes([q])
                self.assertFalse(q.depende_descricao)


class TestPolitica(unittest.TestCase):
    def _aplicar(self, enunciado, tem_imagem):
        q = _questao(enunciado, tem_imagem=tem_imagem)
        pp.marcar_descricoes([q])
        pp.aplicar_politica([q], "ingles")
        return q

    def test_figura_com_descricao_entra(self):
        q = self._aplicar("Descrição da figura: um triângulo. Calcule a área.", True)
        self.assertTrue(q.incluida_corpus)
        self.assertTrue(q.depende_descricao)

    def test_figura_sem_descricao_sai(self):
        q = self._aplicar("Observe a figura. Calcule a área.", True)
        self.assertFalse(q.incluida_corpus)
        self.assertEqual(q.motivo_exclusao, pp.MOTIVO_FIGURA)

    def test_descricao_sem_figura_detectada_entra_marcada(self):
        q = self._aplicar("Descrição do quadro: duas colunas. Qual?", False)
        self.assertTrue(q.incluida_corpus)
        self.assertTrue(q.depende_descricao)


class TestCarregarRevisoesGabarito(unittest.TestCase):
    CSV = "CO_POSICAO;SG_AREA;CO_ITEM;TX_GABARITO;CO_PROVA\n91;CN;64045;E;307\n"

    def _escrever(self, d: Path, letra="E", sha=None):
        (d / "itens.csv").write_text(self.CSV, encoding="latin-1")
        sha = sha or hashlib.sha256((d / "itens.csv").read_bytes()).hexdigest()
        dados = {"fontes": {"md": {"tipo": "microdados_inep", "descricao": "Microdados",
                                   "arquivo": "itens.csv", "sha256": sha}},
                 "itens": [{"ano": 2016, "area": "CN", "numero": 48, "letra": letra,
                            "fonte": "md", "ref": {"co_prova": 307, "co_item": 64045}}],
                 "sem_gabarito": [{"ano": 2016, "area": "CH", "numero": 34, "motivo": "m"}]}
        (d / "rev.json").write_text(json.dumps(dados), encoding="utf-8")
        return d / "rev.json"

    def test_carrega_e_formata_fonte(self):
        with tempfile.TemporaryDirectory() as t:
            idx = pp.carregar_revisoes_gabarito(self._escrever(Path(t)))
        self.assertEqual(idx[(2016, "CN", 48)],
                         {"letra": "E", "fonte": "Microdados (CO_PROVA 307, CO_ITEM 64045)"})
        self.assertEqual(idx[(2016, "CH", 34)], {"motivo": "m"})

    def test_letra_divergente_da_fonte_levanta(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaisesRegex(ValueError, "letra A ≠ E"):
                pp.carregar_revisoes_gabarito(self._escrever(Path(t), letra="A"))

    def test_sha_divergente_levanta(self):
        with tempfile.TemporaryDirectory() as t:
            with self.assertRaisesRegex(ValueError, "sha256"):
                pp.carregar_revisoes_gabarito(self._escrever(Path(t), sha="0" * 64))

    def test_arquivo_do_repo_confere_com_a_fonte(self):
        # levanta se algum hash ou letra do arquivo versionado divergir da fonte
        self.assertTrue(pp.carregar_revisoes_gabarito(pp.REVISOES_GABARITO))


class TestAplicarRevisoesGabarito(unittest.TestCase):
    REV = {(2016, "MT", 1): {"letra": "C", "fonte": "microdados"},
           (2016, "CH", 2): {"motivo": "sem gabarito oficial"}}

    def _q(self, numero, area, letra):
        q = _questao()
        q.numero, q.area_codigo, q.letra_correta = numero, area, letra
        return q

    def test_revisao_vence_e_registra_fonte(self):
        q = self._q(1, "MT", "A")
        pp.aplicar_revisoes_gabarito(2016, [q], self.REV)
        self.assertEqual((q.letra_correta, q.fonte_gabarito), ("C", "microdados"))

    def test_outro_ano_nao_e_afetado(self):
        q = self._q(1, "MT", "A")
        pp.aplicar_revisoes_gabarito(2017, [q], self.REV)
        self.assertEqual((q.letra_correta, q.fonte_gabarito), ("A", None))

    def test_sem_gabarito_exclui_com_motivo_e_sem_aviso(self):
        q = self._q(2, "CH", "B")
        pp.aplicar_revisoes_gabarito(2016, [q], self.REV)
        pp.aplicar_politica([q], "ingles")
        self.assertIsNone(q.letra_correta)
        self.assertFalse(q.incluida_corpus)
        self.assertEqual(q.motivo_exclusao, "sem gabarito oficial")
        self.assertEqual(pp.validar_cobertura_gabarito([q], {(2, None): "B"}), [])


class TestTextoVazado(unittest.TestCase):
    def test_alternativa_desproporcional(self):
        alts = {"A": "4.", "B": "7.", "C": "9.", "D": "10.", "E": "12. φ5 φ6 φ7 5φ + 3 8φ + 5"}
        self.assertTrue(pp._alternativa_desproporcional(alts))
        self.assertFalse(pp._alternativa_desproporcional({L: "texto de tamanho parecido" for L in "ABCDE"}))

    def test_sufixo_vazado_atravessa_frase_sem_ponto_final(self):
        rot = ". Volume de água (L) 0 1 2 3 t (s)"
        alts = {L: f"Segmento liga os pontos (8 ; {i}) e (11 ; 4){rot}" for i, L in enumerate("ABCDE")}
        self.assertTrue(pp._sufixo_vazado(alts))

    def test_sufixo_legitimo_nao_marca(self):
        for suf in (" metros quadrados.", " vezes 10 elevado a 3", ", fecha parêntese"):
            with self.subTest(suf=suf):
                alts = {L: f"{i}{suf}" for i, L in enumerate("ABCDE")}
                self.assertFalse(pp._sufixo_vazado(alts))

    def test_redacao_e_marca_dagua(self):
        self.assertTrue(pp.REDACAO_RE.match("INSTRUÇÕES PARA A REDAÇÃO"))
        self.assertTrue(pp.REDACAO_RE.match("PROPOSTA DE REDAÇÃO"))
        self.assertFalse(pp.REDACAO_RE.match("A proposta de redação do texto"))
        self.assertTrue(pp.WATERMARK_RE.match("ENEM 2022 ENEM 2022 ENEM 2022"))
        self.assertFalse(pp.WATERMARK_RE.match("ENEM 2022"))


class TestDecorativo(unittest.TestCase):
    def test_faixa_que_vaza_a_borda(self):
        self.assertTrue(pp._decorativo(pp.fitz.Rect(-10, -13, 12, 794), 595, 842))
        self.assertTrue(pp._decorativo(pp.fitz.Rect(10, 10, 590, 830), 595, 842))
        self.assertFalse(pp._decorativo(pp.fitz.Rect(31, 174, 536, 334), 595, 842))


class TestToUnicode(unittest.TestCase):
    def test_ler_bfchar_e_bfrange(self):
        cmap = ("1 beginbfchar\n<20> <0020>\nendbfchar\n"
                "2 beginbfrange\n<41> <43> <0061>\n<50> <51> [<00E9> <00E7>]\nendbfrange")
        self.assertEqual(pp._ler_tounicode(cmap),
                         {0x20: " ", 0x41: "a", 0x42: "b", 0x43: "c", 0x50: "é", 0x51: "ç"})

    def test_tabela_arial(self):
        self.assertEqual("".join(pp.ARIAL_GID[g] for g in (70, 82, 80, 3, 112)), "com é")


if __name__ == "__main__":
    unittest.main()
