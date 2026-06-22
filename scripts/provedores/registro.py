#!/usr/bin/env python3
"""Registro de provedores — o ÚNICO ponto a tocar ao adicionar uma LLM (ADR-006).

Mapeia ``modelo.provedor`` (texto exato semeado em db/schema.sql) -> {adaptador,
env da chave, base_url}. Adicionar a Claude = criar provedores/anthropic.py +
1 entrada aqui; o orquestrador não muda. Construtor comum a todos os adaptadores:
``Classe(nome, api_key, base_url)``.

⚠ base_url/env dos provedores não-OpenAI são o melhor palpite; conferir na doc de
cada um antes de rodadas reais.
"""
from __future__ import annotations

import os
from typing import Optional

from .base import ProvedorLLM
from .openai_compat import ProvedorOpenAICompat


class ProvedorNaoDisponivel(RuntimeError):
    """O provedor existe no BD mas não pode rodar agora (adaptador adiado ou
    chave de API ausente). Carrega o motivo legível em ``.motivo``."""

    def __init__(self, motivo: str) -> None:
        super().__init__(motivo)
        self.motivo = motivo


# provedor (== modelo.provedor) -> configuração do adaptador.
PROVEDORES: dict[str, dict] = {
    "OpenAI": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "OPENAI_API_KEY",
        "base_url": None,  # endpoint padrão da OpenAI
    },
    "Google": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "GEMINI_API_KEY",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",  # ⚠
    },
    "Moonshot AI": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "MOONSHOT_API_KEY",
        "base_url": "https://api.moonshot.ai/v1",  # ⚠
    },
    "DeepSeek": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "DEEPSEEK_API_KEY",
        "base_url": "https://api.deepseek.com",  # ⚠
    },
    "Maritaca AI": {
        "classe": ProvedorOpenAICompat,
        "api_key_env": "MARITACA_API_KEY",
        "base_url": "https://chat.maritaca.ai/api",  # ⚠
    },
    # "Anthropic": ADIADO. A Claude é a única fora do padrão OpenAI; usa o SDK
    # oficial `anthropic`. Encaixa aqui como uma entrada + scripts/provedores/anthropic.py.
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
    return cfg["classe"](
        nome=provedor,
        api_key=os.environ[cfg["api_key_env"]],
        base_url=cfg["base_url"],
    )
