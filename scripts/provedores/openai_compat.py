#!/usr/bin/env python3
"""Adaptador para provedores que falam o padrão OpenAI (Chat Completions).

Atende 6 dos 7 modelos (OpenAI, Google, Moonshot, DeepSeek, Maritaca) variando só
``base_url`` e a env da chave; a Claude tem adaptador próprio.
"""
from __future__ import annotations

from typing import Any, Optional

from .base import ProvedorAPI, RequisicaoLLM, RespostaLLM, importar_sdk


def tokens_saida(uso: Any) -> Optional[int]:
    """Saída com o raciocínio incluído. O Gemini deixa os tokens de raciocínio
    fora de ``completion_tokens`` (só entram em ``total_tokens``), mas os cobra
    como saída; OpenAI e DeepSeek já os contam em ``completion_tokens``."""
    if not uso:
        return None
    saida = getattr(uso, "completion_tokens", None)
    entrada = getattr(uso, "prompt_tokens", None)
    total = getattr(uso, "total_tokens", None)
    if isinstance(total, int) and isinstance(entrada, int) and total - entrada > (saida or 0):
        return total - entrada
    return saida


class ProvedorOpenAICompat(ProvedorAPI):
    """Cliente Chat Completions. A config (chave, base_url) vem do registro."""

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
        return params

    def _chamar(self, kwargs: dict) -> Any:
        return self._client.chat.completions.create(**kwargs)

    def _normalizar(self, resp: Any) -> RespostaLLM:
        escolha = resp.choices[0]
        uso = getattr(resp, "usage", None)
        return RespostaLLM(
            texto=escolha.message.content or "",
            tokens_entrada=getattr(uso, "prompt_tokens", None) if uso else None,
            tokens_saida=tokens_saida(uso),
            # logprob da letra exige alinhar token<->letra; adiado (fica NULL). Os
            # logprobs crus (quando pedidos) ficam em 'bruto'.
            logprob_escolhida=None,
            modelo_retornado=getattr(resp, "model", None),
            system_fingerprint=getattr(resp, "system_fingerprint", None),  # nem todo provedor envia
            motivo_parada=getattr(escolha, "finish_reason", None),
            bruto=resp,
        )
