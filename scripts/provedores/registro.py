#!/usr/bin/env python3
"""Registro de provedores — o ÚNICO ponto a tocar ao adicionar uma LLM (ADR-006).

Mapeia ``modelo.provedor`` (texto exato semeado em db/schema.sql) -> {adaptador,
env da chave, base_url, extra_body opcional}; o orquestrador não muda. Construtor
comum a todos os adaptadores: ``Classe(nome, api_key, base_url)``. Endpoints
conferidos na doc de cada provedor em 2026-10-23.
"""
from __future__ import annotations

import os
from typing import Optional

from .anthropic import ProvedorAnthropic
from .base import ProvedorLLM
from .openai_compat import ProvedorOpenAICompat


class ProvedorNaoDisponivel(RuntimeError):
    """O provedor existe no BD mas não pode rodar agora (sem adaptador ou chave
    de API ausente). Carrega o motivo legível em ``.motivo``."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


# Kimi K2.6 e DeepSeek Flash pensam por padrão; desligado para seguirem como os
# modelos de chat que substituem (kimi-k2-0711-preview e deepseek-chat).
SEM_THINKING = {"thinking": {"type": "disabled"}}

# provedor (== modelo.provedor) -> configuração do adaptador.
PROVEDORES: dict[str, dict] = {
    "OpenAI": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "OPENAI_API_KEY",
        "base_url": None,  # endpoint padrão da OpenAI
    },
    "Anthropic": {
        "classe": ProvedorAnthropic,
        "api_key_env": "ANTHROPIC_API_KEY",
        "base_url": None,  # endpoint padrão da Anthropic
    },
    "Google": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
    },
    "Moonshot AI": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "MOONSHOT_API_KEY",
        "base_url": "https://api.moonshot.ai/v1",
        "extra_body": SEM_THINKING,
    },
    "DeepSeek": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url": "https://api.deepseek.com",
        "extra_body": SEM_THINKING,
    },
    "Maritaca AI": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "MARITACA_API_KEY",
        "base_url": "https://chat.maritaca.ai/api",
    },
}


def motivo_indisponivel(provedor: str) -> Optional[str]:
    """Devolve None se o provedor pode rodar agora, ou o motivo (str) se não."""
    cfg = PROVEDORES.get(provedor)
    if cfg is None:
        return f"adaptador para o provedor '{provedor}' ainda não implementado"
    env = cfg["api_key_env"]
    if not os.environ.get(env):
        return f"chave de API ausente: defina a variável de ambiente {env}"
    return None


def obter_provedor(provedor: str) -> ProvedorLLM:
    """Instancia o adaptador do provedor. Levanta ProvedorNaoDisponivel se o
    adaptador não existe ou a chave não está no ambiente."""
    motivo = motivo_indisponivel(provedor)
    if motivo is not None:
        raise ProvedorNaoDisponivel(motivo)
    cfg = PROVEDORES[provedor]
    extras = {"extra_body": cfg["extra_body"]} if "extra_body" in cfg else {}
    return cfg["classe"](
        nome=provedor,
        api_key=os.environ[cfg["api_key_env"]],
        base_url=cfg["base_url"],
        **extras,
    )
