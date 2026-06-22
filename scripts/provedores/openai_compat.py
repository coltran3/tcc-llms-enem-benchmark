#!/usr/bin/env python3
"""Adaptador para provedores que falam o padrão OpenAI (Chat Completions).

Um único adaptador atende 5 dos 6 modelos do benchmark — OpenAI, Google (Gemini
via endpoint OpenAI-compatível), Moonshot (Kimi), DeepSeek e Maritaca (Sabiá) —
variando só ``base_url`` e a env var da chave. A Claude é o único fora desse
padrão e ganha um adaptador próprio depois (ver registro.py).

O SDK ``openai`` é importado de forma preguiçosa (dentro do __init__) para que o
pacote ``provedores`` continue importável sem a dependência instalada — o
provedor falso do --dry-run não precisa dela.
"""
from __future__ import annotations

from typing import Optional

from .base import ErroProvedor, ProvedorLLM, RequisicaoLLM, RespostaLLM


class ProvedorOpenAICompat(ProvedorLLM):
    """Cliente Chat Completions. A config (chave, base_url) vem do registro."""

    def __init__(self, *, nome: str, api_key: str, base_url: Optional[str] = None,
                 timeout: float = 120.0, max_retries: int = 3) -> None:
        self.nome = nome
        try:
            from openai import OpenAI
        except ImportError as e:  # pragma: no cover - mensagem de setup
            raise ErroProvedor(
                "pacote 'openai' não instalado — rode: pip install -r requirements.txt"
            ) from e
        # base_url=None usa o endpoint padrão da OpenAI; os demais provedores
        # OpenAI-compatíveis passam a sua própria URL.
        self._client = OpenAI(api_key=api_key, base_url=base_url,
                              timeout=timeout, max_retries=max_retries)

    def responder(self, req: RequisicaoLLM) -> RespostaLLM:
        kwargs: dict = dict(
            model=req.identificador_api,
            messages=req.mensagens,
            max_tokens=req.max_tokens,
        )
        # temperatura=None => não enviar (usa o padrão da API). Caso contrário,
        # envia o valor (0 = determinístico, escolha do benchmark).
        if req.temperatura is not None:
            kwargs["temperature"] = req.temperatura
        if req.pedir_logprobs:
            kwargs["logprobs"] = True

        try:
            resp = self._client.chat.completions.create(**kwargs)
        except Exception as e:  # noqa: BLE001 - normaliza qualquer falha do SDK
            raise ErroProvedor(f"{self.nome}: {type(e).__name__}: {e}") from e

        escolha = resp.choices[0]
        texto = escolha.message.content or ""
        uso = getattr(resp, "usage", None)
        return RespostaLLM(
            texto=texto,
            tokens_entrada=getattr(uso, "prompt_tokens", None) if uso else None,
            tokens_saida=getattr(uso, "completion_tokens", None) if uso else None,
            # logprob da letra escolhida exige alinhar token<->letra; deixado p/
            # uma etapa futura. Os logprobs crus (quando pedidos) ficam em 'bruto'.
            logprob_escolhida=None,
            bruto=getattr(escolha, "logprobs", None),
        )
