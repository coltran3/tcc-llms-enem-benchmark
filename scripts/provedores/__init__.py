"""Camada de integração com as LLMs — adaptadores de provedor.

Contrato neutro à API (base.py): o orquestrador fala em mensagens role/content e
recebe RespostaLLM, sem saber se por trás está a OpenAI, a Anthropic ou qualquer
outro. Para adicionar uma LLM, ver registro.py.
"""
from __future__ import annotations

from .base import ErroProvedor, ProvedorLLM, RequisicaoLLM, RespostaLLM
from .registro import (
    PROVEDORES,
    ProvedorNaoDisponivel,
    motivo_indisponivel,
    obter_provedor,
)

__all__ = [
    "ErroProvedor",
    "ProvedorLLM",
    "RequisicaoLLM",
    "RespostaLLM",
    "PROVEDORES",
    "ProvedorNaoDisponivel",
    "motivo_indisponivel",
    "obter_provedor",
]
