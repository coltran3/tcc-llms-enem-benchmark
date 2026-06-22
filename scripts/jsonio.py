"""IO de JSON compartilhado: leitura tolerante e escrita ATÔMICA (tmp + replace).

Num lugar só para download_provas e parse_provas não divergirem — o manifesto não
pode ficar truncado por uma interrupção no meio do json.dump.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# Sentinela para distinguir "sem default" (deve falhar se faltar) de default=None.
_SEM_DEFAULT = object()


def ler_json(caminho: Path, *, default: Any = _SEM_DEFAULT) -> Any:
    """Lê e parseia um JSON. Faltando o arquivo: devolve ``default`` se fornecido
    (uso incremental), senão deixa o ``FileNotFoundError`` propagar (falha alto)."""
    if not caminho.exists():
        if default is _SEM_DEFAULT:
            raise FileNotFoundError(caminho)
        return default
    with caminho.open(encoding="utf-8") as fh:
        return json.load(fh)


def escrever_json_atomico(caminho: Path, dados: Any, *, sort_keys: bool = False) -> None:
    """Grava num ``.tmp`` e renomeia (atômico)."""
    caminho.parent.mkdir(parents=True, exist_ok=True)
    tmp = caminho.with_suffix(caminho.suffix + ".tmp")
    try:
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(dados, fh, ensure_ascii=False, indent=2, sort_keys=sort_keys)
            fh.write("\n")
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    tmp.replace(caminho)
