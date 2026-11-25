#!/usr/bin/env python3
"""Contrato neutro à API para os provedores de LLM (detalhes em
docs/architecture.md, ADR-006).

O orquestrador fala em mensagens ``role``/``content`` e recebe uma ``RespostaLLM``;
um adaptador faz só "mensagens entram -> texto + uso saem". A extração da letra e o
reprompt ficam no orquestrador (iguais para todo modelo). Provedor novo = subclasse
de ``ProvedorAPI`` + entrada em ``registro.py``, sem tocar o orquestrador.
"""
from __future__ import annotations

import importlib
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional


class ErroProvedor(RuntimeError):
    """Falha ao obter resposta do provedor (rede, rate limit, 5xx, etc.). O
    orquestrador captura, marca a execução como 'erro' e segue — não derruba o lote."""


class ErroDefinitivo(ErroProvedor):
    """Falha que se repetiria em toda chamada do modelo (chave inválida, sem saldo,
    sem acesso, modelo inexistente). O orquestrador para de chamar aquele modelo."""


# 401 chave inválida, 402 sem saldo, 403 sem acesso, 404 modelo inexistente.
# 400 fica de fora: pode ser de uma questão só, e parar o modelo perderia o resto.
STATUS_DEFINITIVOS = {401, 402, 403, 404}
# A OpenAI devolve saldo esgotado como 429, o mesmo status do rate limit.
CODIGOS_DEFINITIVOS = {"insufficient_quota"}


def eh_definitivo(erro: Exception) -> bool:
    """Lê ``status_code``/``code``, que as exceções de API dos SDKs openai e anthropic têm."""
    return (getattr(erro, "status_code", None) in STATUS_DEFINITIVOS
            or getattr(erro, "code", None) in CODIGOS_DEFINITIVOS)


@dataclass(frozen=True)
class RequisicaoLLM:
    """Tudo que um adaptador precisa para uma chamada. Provider-neutro."""

    identificador_api: str             # versão exata do modelo (modelo.identificador_api)
    mensagens: list[dict]              # [{"role": "system"|"user"|"assistant", "content": str}, ...]
    temperatura: Optional[float] = None  # None = não enviar (usa o padrão da API; default do benchmark)
    max_tokens: int = 4096
    pedir_logprobs: bool = False       # só tem efeito onde o provedor expõe logprobs
    # modelo.parametros_api: campos próprios do modelo (ex.: raciocínio desligado),
    # enviados como estão no corpo da chamada.
    parametros_extra: dict = field(default_factory=dict)


@dataclass(frozen=True)
class RespostaLLM:
    """O que todo adaptador devolve, independente do provedor."""

    texto: str                              # saída integral do modelo (vai p/ resposta.texto_bruto)
    tokens_entrada: Optional[int] = None
    tokens_saida: Optional[int] = None
    # INATIVO: nenhum adaptador preenche (alinhar token<->letra ficou p/ depois) —
    # fica NULL, não assuma na análise. Logprobs crus, quando pedidos, vão em `bruto`.
    logprob_escolhida: Optional[float] = None
    # Versão que o provedor diz ter servido. Não explica uma variação, mas acusa
    # troca de modelo/backend atrás do mesmo identificador durante a coleta.
    modelo_retornado: Optional[str] = None
    system_fingerprint: Optional[str] = None
    # Valor cru do provedor (finish_reason da OpenAI, stop_reason da Anthropic):
    # separa resposta cortada por max_tokens ('length'/'max_tokens') de resposta sem letra.
    motivo_parada: Optional[str] = None
    # Resumo do raciocínio interno, quando o provedor o devolve (Anthropic com raciocínio
    # ligado). Não é a cadeia visível: essa vem em `texto`.
    resumo_raciocinio: Optional[str] = None
    bruto: Any = field(default=None, repr=False)  # objeto de resposta do SDK, p/ auditoria/debug


class ProvedorLLM(ABC):
    """Interface de um provedor: só ``responder``. O provedor falso do --dry-run
    implementa direto; as APIs reais herdam de ``ProvedorAPI``."""

    #: nome legível do provedor, usado em logs (ex.: "OpenAI", "Anthropic").
    nome: str = "?"

    @abstractmethod
    def responder(self, req: RequisicaoLLM) -> RespostaLLM:
        """Faz uma chamada e devolve a resposta normalizada.

        Deve levantar ``ErroProvedor`` em falhas recuperáveis de chamada (rede,
        rate limit, 5xx) e ``ErroDefinitivo`` nas que se repetiriam em toda
        chamada — o orquestrador trata, não o adaptador.
        """
        raise NotImplementedError


class ProvedorAPI(ProvedorLLM):
    """Base das APIs reais. Concentra o que precisa ser igual para todo modelo
    (timeout, tentativas, max_tokens, regra da temperatura, parâmetros do modelo,
    normalização de erro); a subclasse implementa só os quatro ganchos do SDK.

    ``campo_max_tokens`` é o nome do limite de saída na API: a OpenAI exige
    ``max_completion_tokens`` nos modelos de raciocínio (GPT-5.x)."""

    def __init__(self, *, nome: str, api_key: str, base_url: Optional[str] = None,
                 campo_max_tokens: str = "max_tokens",
                 timeout: float = 120.0, max_retries: int = 3) -> None:
        self.nome = nome
        self.campo_max_tokens = campo_max_tokens
        self._client = self._criar_cliente(api_key=api_key, base_url=base_url,
                                           timeout=timeout, max_retries=max_retries)

    def responder(self, req: RequisicaoLLM) -> RespostaLLM:
        kwargs: dict = {"model": req.identificador_api, self.campo_max_tokens: req.max_tokens}
        # None => não enviar (usa o padrão da API, default do benchmark).
        if req.temperatura is not None:
            kwargs["temperature"] = req.temperatura
        kwargs.update(self._parametros(req))
        # extra_body (aceito pelos SDKs openai e anthropic) mescla os campos no JSON
        # da requisição, inclusive os fora do padrão do SDK.
        if req.parametros_extra:
            kwargs["extra_body"] = req.parametros_extra
        try:
            resp = self._chamar(kwargs)
        except Exception as e:  # noqa: BLE001 - normaliza qualquer falha do SDK
            classe = ErroDefinitivo if eh_definitivo(e) else ErroProvedor
            raise classe(f"{self.nome}: {type(e).__name__}: {e}") from e
        return self._normalizar(resp)

    @abstractmethod
    def _criar_cliente(self, *, api_key: str, base_url: Optional[str],
                       timeout: float, max_retries: int) -> Any:
        """Importa o SDK (preguiçoso: o pacote importa sem ele) e devolve o cliente."""

    @abstractmethod
    def _parametros(self, req: RequisicaoLLM) -> dict:
        """Campos da chamada que dependem do formato do provedor (mensagens etc.)."""

    @abstractmethod
    def _chamar(self, kwargs: dict) -> Any:
        """Faz a chamada no SDK com os kwargs já montados."""

    @abstractmethod
    def _normalizar(self, resp: Any) -> RespostaLLM:
        """Converte a resposta do SDK em ``RespostaLLM``."""


def importar_sdk(modulo: str) -> Any:
    """Importa o SDK de um adaptador, com mensagem de setup se faltar."""
    try:
        return importlib.import_module(modulo)
    except ImportError as e:  # pragma: no cover - mensagem de setup
        raise ErroProvedor(
            f"pacote '{modulo}' não instalado — rode: pip install -r requirements.txt"
        ) from e
