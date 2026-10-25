#!/usr/bin/env python3
"""Adaptador para provedores que falam o padrão OpenAI (Chat Completions).

Atende 5 dos 6 modelos (OpenAI, Google, Moonshot, DeepSeek, Maritaca) variando só
``base_url``, a env da chave e ``extra_body``; a Claude tem adaptador próprio.
"""
from __future__ import annotations

from typing import Any, Optional

from .base import ProvedorAPI, RequisicaoLLM, RespostaLLM, importar_sdk


class ProvedorOpenAICompat(ProvedorAPI):
    """Cliente Chat Completions. A config (chave, base_url, extra_body) vem do registro.
    ``extra_body`` leva campos fora do padrão OpenAI, enviados em toda chamada."""

    def __init__(self, *, extra_body: Optional[dict] = None, **config: Any) -> None:
        self._extra_body = extra_body
        super().__init__(**config)

    def _criar_cliente(self, *, api_key: str, base_url: Optional[str],
                       timeout: float, max_retries: int) -> Any:
        # base_url=None usa o endpoint padrão da OpenAI; os demais provedores
        # OpenAI-compatíveis passam a sua própria URL.
        return importar_sdk("openai").OpenAI(api_key=api_key, base_url=base_url,
                                              timeout=timeout, max_retries=max_retries)

    def _parametros(self, req: RequisicaoLLM) -> dict:
        params: dict = {"messages": req.mensagens}
        if req.pedir_logprobs:
            params["logprobs"] = True
        if self._extra_body:
            params["extra_body"] = self._extra_body
        return params

    def _chamar(self, kwargs: dict) -> Any:
        return self._client.chat.completions.create(**kwargs)

    def _normalizar(self, resp: Any) -> RespostaLLM:
        escolha = resp.choices[0]
        uso = getattr(resp, "usage", None)
        return RespostaLLM(
            texto=escolha.message.content or "",
            tokens_entrada=getattr(uso, "prompt_tokens", None) if uso else None,
            tokens_saida=getattr(uso, "completion_tokens", None) if uso else None,
            # logprob da letra exige alinhar token<->letra; adiado (fica NULL). Os
            # logprobs crus (quando pedidos) ficam em 'bruto'.
            logprob_escolhida=None,
            modelo_retornado=getattr(resp, "model", None),
            system_fingerprint=getattr(resp, "system_fingerprint", None),  # nem todo provedor envia
            motivo_parada=getattr(escolha, "finish_reason", None),
            bruto=resp,
        )
