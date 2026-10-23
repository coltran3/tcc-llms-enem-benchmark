#!/usr/bin/env python3
"""Contrato neutro à API para os provedores de LLM (detalhes em
docs/architecture.md, ADR-006).

O orquestrador fala em mensagens ``role``/``content`` e recebe uma ``RespostaLLM``;
um adaptador faz só "mensagens entram -> texto + uso saem". A extração da letra e o
reprompt ficam no orquestrador (iguais para todo modelo). Provedor novo = subclasse
de ``ProvedorLLM`` + entrada em ``registro.py``, sem tocar o orquestrador.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional


class ErroProvedor(RuntimeError):
    """Falha ao obter resposta do provedor (rede, auth, rate limit, etc.). O
    orquestrador captura, marca a execução como 'erro' e segue — não derruba o lote."""


@dataclass(frozen=True)
class RequisicaoLLM:
    """Tudo que um adaptador precisa para uma chamada. Provider-neutro."""

    identificador_api: str             # versão exata do modelo (modelo.identificador_api)
    mensagens: list[dict]              # [{"role": "system"|"user"|"assistant", "content": str}, ...]
    temperatura: Optional[float] = None  # None = não enviar (usa o padrão da API; default do benchmark)
    max_tokens: int = 4096
    pedir_logprobs: bool = False       # só tem efeito onde o provedor expõe logprobs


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
    bruto: Any = field(default=None, repr=False)  # payload cru, p/ auditoria/debug


class ProvedorLLM(ABC):
    """Interface de um provedor. Subclasses recebem a config no __init__
    (vinda do registro) e implementam apenas ``responder``."""

    #: nome legível do provedor, usado em logs (ex.: "OpenAI", "Anthropic").
    nome: str = "?"

    @abstractmethod
    def responder(self, req: RequisicaoLLM) -> RespostaLLM:
        """Faz uma chamada e devolve a resposta normalizada.

        Deve levantar ``ErroProvedor`` em falhas recuperáveis de chamada (rede,
        rate limit, 5xx) — o orquestrador trata, não o adaptador.
        """
        raise NotImplementedError
