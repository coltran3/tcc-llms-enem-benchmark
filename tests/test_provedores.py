"""Camada de provedores: indisponibilidade e o contrato por string entre o seed
do schema e o registro de adaptadores."""
import os
import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

RAIZ = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(RAIZ / "scripts"))

from provedores import (  # noqa: E402
    PROVEDORES,
    ErroDefinitivo,
    ErroProvedor,
    RequisicaoLLM,
    motivo_indisponivel,
    obter_provedor,
)
from provedores.anthropic import ProvedorAnthropic, separar_system  # noqa: E402
from provedores.openai_compat import ProvedorOpenAICompat, tokens_saida  # noqa: E402


def _provedores_semeados() -> list:
    """Extrai os valores de modelo.provedor do seed em db/schema.sql."""
    txt = (RAIZ / "db" / "schema.sql").read_text(encoding="utf-8")
    m = re.search(r"INSERT\s+INTO\s+modelo\b.*?VALUES(.*?);", txt, re.S | re.I)
    assert m, "seed de modelo não encontrado em db/schema.sql"
    # cada linha de valores é ('nome', 'provedor', ...); captura o 2º literal.
    return re.findall(r"\(\s*'[^']*'\s*,\s*'([^']*)'", m.group(1))


class TestContratoSeedRegistro(unittest.TestCase):
    def test_todo_provedor_semeado_tem_adaptador(self):
        # Fecha o drift BD<->registro: um typo num dos lados falharia só em runtime.
        for prov in _provedores_semeados():
            with self.subTest(provedor=prov):
                self.assertIn(prov, PROVEDORES,
                              f"provedor semeado '{prov}' não está em PROVEDORES")

    def test_todo_adaptador_registrado_esta_semeado(self):
        semeados = set(_provedores_semeados())
        for prov in PROVEDORES:
            with self.subTest(provedor=prov):
                self.assertIn(prov, semeados, f"adaptador '{prov}' sem modelo no seed")

    def test_seed_tem_os_sete_modelos(self):
        self.assertEqual(len(_provedores_semeados()), 7)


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


class _ClienteFalso:
    """Imita ``client.messages.create`` / ``client.chat.completions.create``:
    guarda os kwargs e devolve a resposta montada no teste (ou levanta ``erro``)."""

    def __init__(self, resposta=None, erro=None):
        self.kwargs = None
        self._resposta = resposta
        self._erro = erro
        self.messages = self.completions = self
        self.chat = self

    def create(self, **kwargs):
        self.kwargs = kwargs
        if self._erro is not None:
            raise self._erro
        return self._resposta


class _ErroAPI(Exception):
    """Imita as exceções de API dos SDKs, que trazem ``status_code`` e ``code``."""

    def __init__(self, status_code, code=None):
        super().__init__(f"HTTP {status_code}")
        self.status_code = status_code
        self.code = code


def _com_cliente(classe, cliente, **config):
    """Instancia o adaptador pelo __init__ real, trocando só o cliente do SDK."""
    subclasse = type(classe.__name__, (classe,),
                     {"_criar_cliente": lambda self, **_: cliente})
    return subclasse(nome="teste", api_key="sk-teste", **config)


def _resposta_anthropic(**campos):
    base = dict(
        content=[SimpleNamespace(type="text", text="Raciocínio.\nRESPOSTA: C")],
        usage=SimpleNamespace(input_tokens=120, output_tokens=40),
        model="claude-haiku-4-5-20251001",
        stop_reason="end_turn",
    )
    base.update(campos)
    return SimpleNamespace(**base)


def _resposta_openai(finish_reason="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="RESPOSTA: A"),
                                 logprobs=None, finish_reason=finish_reason)],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
        model="deepseek-flash",
        system_fingerprint=None,
    )


MENSAGENS = [
    {"role": "system", "content": "Você resolve questões do ENEM."},
    {"role": "user", "content": "Questão..."},
]

ADAPTADORES = [
    (ProvedorAnthropic, _resposta_anthropic),
    (ProvedorOpenAICompat, _resposta_openai),
]


class TestRegrasComuns(unittest.TestCase):
    """Regras da ProvedorAPI que precisam valer igual para todo adaptador."""

    def _chamar(self, classe, resposta, **req):
        cliente = _ClienteFalso(resposta())
        _com_cliente(classe, cliente).responder(
            RequisicaoLLM(identificador_api="m", mensagens=MENSAGENS, **req))
        return cliente.kwargs

    def test_temperatura_none_nao_e_enviada(self):
        for classe, resposta in ADAPTADORES:
            with self.subTest(adaptador=classe.__name__):
                self.assertNotIn("temperature", self._chamar(classe, resposta))

    def test_temperatura_zero_e_enviada(self):
        for classe, resposta in ADAPTADORES:
            with self.subTest(adaptador=classe.__name__):
                self.assertEqual(self._chamar(classe, resposta, temperatura=0)["temperature"], 0)

    def test_modelo_e_max_tokens(self):
        for classe, resposta in ADAPTADORES:
            with self.subTest(adaptador=classe.__name__):
                kwargs = self._chamar(classe, resposta, max_tokens=123)
                self.assertEqual((kwargs["model"], kwargs["max_tokens"]), ("m", 123))

    def test_parametros_do_modelo_vao_no_extra_body(self):
        for classe, resposta in ADAPTADORES:
            with self.subTest(adaptador=classe.__name__):
                kwargs = self._chamar(classe, resposta,
                                      parametros_extra={"reasoning_effort": "none"})
                self.assertEqual(kwargs["extra_body"], {"reasoning_effort": "none"})

    def test_sem_parametros_do_modelo_nao_envia_extra_body(self):
        for classe, resposta in ADAPTADORES:
            with self.subTest(adaptador=classe.__name__):
                self.assertNotIn("extra_body", self._chamar(classe, resposta))

    def test_falha_do_sdk_vira_erro_provedor(self):
        for classe, _ in ADAPTADORES:
            with self.subTest(adaptador=classe.__name__):
                provedor = _com_cliente(classe, _ClienteFalso(erro=TimeoutError("lento")))
                with self.assertRaises(ErroProvedor) as ctx:
                    provedor.responder(RequisicaoLLM(identificador_api="m", mensagens=MENSAGENS))
                self.assertIn("TimeoutError", str(ctx.exception))
                self.assertNotIsInstance(ctx.exception, ErroDefinitivo)

    def _erro_levantado(self, classe, erro):
        provedor = _com_cliente(classe, _ClienteFalso(erro=erro))
        with self.assertRaises(ErroProvedor) as ctx:
            provedor.responder(RequisicaoLLM(identificador_api="m", mensagens=MENSAGENS))
        return ctx.exception

    def test_status_que_se_repetiria_vira_erro_definitivo(self):
        for classe, _ in ADAPTADORES:
            for status in (401, 402, 403, 404):
                with self.subTest(adaptador=classe.__name__, status=status):
                    erro = self._erro_levantado(classe, _ErroAPI(status))
                    self.assertIsInstance(erro, ErroDefinitivo)

    def test_status_transitorio_ou_de_uma_questao_nao_e_definitivo(self):
        for classe, _ in ADAPTADORES:
            for status in (400, 429, 500, 529):
                with self.subTest(adaptador=classe.__name__, status=status):
                    erro = self._erro_levantado(classe, _ErroAPI(status))
                    self.assertNotIsInstance(erro, ErroDefinitivo)

    def test_saldo_esgotado_da_openai_e_definitivo(self):
        erro = self._erro_levantado(ProvedorOpenAICompat,
                                    _ErroAPI(429, code="insufficient_quota"))
        self.assertIsInstance(erro, ErroDefinitivo)


class TestObterProvedor(unittest.TestCase):
    def test_instancia_todo_provedor_registrado(self):
        # Cria os clientes reais dos SDKs (sem chamada de rede) com chave de teste.
        for prov, cfg in PROVEDORES.items():
            with self.subTest(provedor=prov):
                anterior = os.environ.get(cfg["api_key_env"])
                os.environ[cfg["api_key_env"]] = "sk-teste"
                try:
                    provedor = obter_provedor(prov)
                finally:
                    if anterior is None:
                        os.environ.pop(cfg["api_key_env"], None)
                    else:
                        os.environ[cfg["api_key_env"]] = anterior
                self.assertIsInstance(provedor, cfg["classe"])
                self.assertEqual(provedor.nome, prov)
                self.assertEqual(provedor.campo_max_tokens,
                                 cfg.get("opcoes", {}).get("campo_max_tokens", "max_tokens"))


class TestAdaptadorAnthropic(unittest.TestCase):
    def test_separar_system(self):
        sistema, conversa = separar_system(MENSAGENS)
        self.assertEqual(sistema, "Você resolve questões do ENEM.")
        self.assertEqual(conversa, [{"role": "user", "content": "Questão..."}])

    def test_resposta_normalizada(self):
        cliente = _ClienteFalso(_resposta_anthropic(stop_reason="max_tokens"))
        resp = _com_cliente(ProvedorAnthropic, cliente).responder(
            RequisicaoLLM(identificador_api="claude-haiku-4-5-20251001", mensagens=MENSAGENS))
        self.assertEqual(resp.texto, "Raciocínio.\nRESPOSTA: C")
        self.assertEqual((resp.tokens_entrada, resp.tokens_saida), (120, 40))
        self.assertEqual(resp.modelo_retornado, "claude-haiku-4-5-20251001")
        self.assertEqual(resp.motivo_parada, "max_tokens")
        self.assertIsNone(resp.system_fingerprint)

    def test_system_vai_no_parametro_e_logprobs_ignorado(self):
        cliente = _ClienteFalso(_resposta_anthropic())
        _com_cliente(ProvedorAnthropic, cliente).responder(
            RequisicaoLLM(identificador_api="m", mensagens=MENSAGENS, pedir_logprobs=True))
        self.assertEqual(cliente.kwargs["system"], "Você resolve questões do ENEM.")
        self.assertTrue(all(m["role"] != "system" for m in cliente.kwargs["messages"]))
        self.assertNotIn("logprobs", cliente.kwargs)

    def test_ignora_blocos_que_nao_sao_texto(self):
        cliente = _ClienteFalso(_resposta_anthropic(content=[
            SimpleNamespace(type="thinking", thinking="..."),
            SimpleNamespace(type="text", text="RESPOSTA: B"),
        ]))
        resp = _com_cliente(ProvedorAnthropic, cliente).responder(
            RequisicaoLLM(identificador_api="m", mensagens=MENSAGENS))
        self.assertEqual(resp.texto, "RESPOSTA: B")
        self.assertEqual(resp.resumo_raciocinio, "...")

    def test_sem_raciocinio_o_resumo_fica_nulo(self):
        cliente = _ClienteFalso(_resposta_anthropic())
        resp = _com_cliente(ProvedorAnthropic, cliente).responder(
            RequisicaoLLM(identificador_api="m", mensagens=MENSAGENS))
        self.assertIsNone(resp.resumo_raciocinio)


class TestAdaptadorOpenAICompat(unittest.TestCase):
    def test_resposta_normalizada(self):
        cliente = _ClienteFalso(_resposta_openai(finish_reason="length"))
        resp = _com_cliente(ProvedorOpenAICompat, cliente).responder(
            RequisicaoLLM(identificador_api="deepseek-flash", mensagens=MENSAGENS))
        self.assertEqual(resp.texto, "RESPOSTA: A")
        self.assertEqual((resp.tokens_entrada, resp.tokens_saida), (10, 5))
        self.assertEqual(resp.modelo_retornado, "deepseek-flash")
        self.assertEqual(resp.motivo_parada, "length")

    def test_saida_inclui_raciocinio_fora_de_completion_tokens(self):
        # Gemini 4: completion_tokens=127, mas total_tokens traz 1.107 de raciocínio.
        uso = SimpleNamespace(prompt_tokens=1129, completion_tokens=127, total_tokens=2363)
        self.assertEqual(tokens_saida(uso), 1234)
        uso_openai = SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15)
        self.assertEqual(tokens_saida(uso_openai), 5)
        self.assertIsNone(tokens_saida(None))

    def test_campo_max_tokens_configuravel(self):
        cliente = _ClienteFalso(_resposta_openai())
        _com_cliente(ProvedorOpenAICompat, cliente,
                     campo_max_tokens="max_completion_tokens").responder(
            RequisicaoLLM(identificador_api="gpt-5.6-sol", mensagens=MENSAGENS, max_tokens=99))
        self.assertEqual(cliente.kwargs["max_completion_tokens"], 99)
        self.assertNotIn("max_tokens", cliente.kwargs)


if __name__ == "__main__":
    unittest.main()
