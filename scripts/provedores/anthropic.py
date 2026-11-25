#!/usr/bin/env python3
"""Adaptador para a Claude (Messages API, SDK oficial ``anthropic``).

A única diferença de contrato para o padrão OpenAI é o system prompt: a Messages
API o recebe no parâmetro ``system``, não como mensagem.
"""
from __future__ import annotations

from typing import Any, Optional

from .base import ProvedorAPI, RequisicaoLLM, RespostaLLM, importar_sdk


def separar_system(mensagens: list[dict]) -> tuple[str, list[dict]]:
    """Tira as mensagens ``system`` do histórico e as junta no system prompt."""
    sistema = [m["content"] for m in mensagens if m["role"] == "system"]
    conversa = [m for m in mensagens if m["role"] != "system"]
    return "\n\n".join(sistema), conversa


class ProvedorAnthropic(ProvedorAPI):
    """Cliente Messages API. A config (chave) vem do registro. A API 2026-10-21
    recusa temperature; o SDK 0.x ainda fala 2023-06-01, que aceita (requirements.txt)."""

    def _criar_cliente(self, *, api_key: str, base_url: Optional[str],
                       timeout: float, max_retries: int) -> Any:
        return importar_sdk("anthropic").Anthropic(api_key=api_key, base_url=base_url,
                                                    timeout=timeout, max_retries=max_retries)

    def _parametros(self, req: RequisicaoLLM) -> dict:
        # pedir_logprobs é ignorado: a Messages API não expõe logprobs.
        sistema, conversa = separar_system(req.mensagens)
        params: dict = {"messages": conversa}
        if sistema:
            params["system"] = sistema
        return params

    def _chamar(self, kwargs: dict) -> Any:
        return self._client.messages.create(**kwargs)

    def _normalizar(self, resp: Any) -> RespostaLLM:
        resumo = "\n\n".join(b.thinking for b in resp.content
                             if b.type == "thinking" and getattr(b, "thinking", ""))
        return RespostaLLM(
            texto="".join(b.text for b in resp.content if b.type == "text"),
            resumo_raciocinio=resumo or None,
            tokens_entrada=resp.usage.input_tokens,
            tokens_saida=resp.usage.output_tokens,
            modelo_retornado=resp.model,
            motivo_parada=resp.stop_reason,
            bruto=resp,
        )
