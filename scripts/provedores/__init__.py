"""Camada de integração com as LLMs — adaptadores de provedor (ADR-006).

Contrato neutro à API em base.py; ponto de extensão em registro.py.
"""
from __future__ import annotations

from .base import (
    ErroDefinitivo,
    ErroProvedor,
    ProvedorAPI,
    ProvedorLLM,
    RequisicaoLLM,
    RespostaLLM,
)
from .registro import (
    PROVEDORES,
    ProvedorNaoDisponivel,
    motivo_indisponivel,
    obter_provedor,
)

__all__ = [
    "ErroDefinitivo",
    "ErroProvedor",
    "ProvedorAPI",
    "ProvedorLLM",
    "RequisicaoLLM",
    "RespostaLLM",
    "PROVEDORES",
    "ProvedorNaoDisponivel",
    "motivo_indisponivel",
    "obter_provedor",
]
