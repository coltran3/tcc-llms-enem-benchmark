#!/usr/bin/env python3
"""Contrato neutro à API para os provedores de LLM.

A abstração é proposital e minimamente acoplada: o orquestrador fala em
mensagens ``role``/``content`` (a língua franca que tanto a API da OpenAI quanto
a da Anthropic mapeiam sem perda) e recebe de volta uma ``RespostaLLM``. A
extração da letra (A–E) e o reprompt vivem no orquestrador — iguais para todo
modelo, para o benchmark ser justo — então um adaptador faz só uma coisa:
"mensagens entram -> texto + uso saem".

Adicionar um provedor novo (ex.: a Claude, único fora do padrão OpenAI) é
escrever uma subclasse de ``ProvedorLLM`` e registrá-la em ``registro.py``.
Nada disso toca o orquestrador.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Optional


class ErroProvedor(RuntimeError):
    """Falha ao obter uma resposta do provedor (rede, auth, rate limit, etc.).

    O orquestrador captura isso, marca a execução como 'erro' e segue para a
    próxima — uma chamada que falha nunca derruba o lote inteiro.
    """


@dataclass(frozen=True)
class RequisicaoLLM:
    """Tudo que um adaptador precisa para uma chamada. Provider-neutro."""

    identificador_api: str             # versão exata do modelo (modelo.identificador_api)
    mensagens: list[dict]              # [{"role": "system"|"user"|"assistant", "content": str}, ...]
    temperatura: Optional[float] = 0.0  # None = não enviar (usa o padrão da API)
    max_tokens: int = 4096
    pedir_logprobs: bool = False       # só tem efeito onde o provedor expõe logprobs


@dataclass(frozen=True)
class RespostaLLM:
    """O que todo adaptador devolve, independente do provedor."""

    texto: str                              # saída integral do modelo (vai p/ resposta.texto_bruto)
    tokens_entrada: Optional[int] = None
    tokens_saida: Optional[int] = None
    logprob_escolhida: Optional[float] = None  # logprob do token da letra, quando disponível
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
