"""Grava configuração no arquivo .env ao lado do programa, sem depender do
painel local do Windows.

Serve tanto para o painel quanto para a configuração feita pelo Discord na
cópia self-host (modo cliente). Mantém o .env como fonte única da verdade: a
chave é atualizada se já existir, senão é acrescentada, e o os.environ do
processo também é atualizado na hora.
"""

from __future__ import annotations

import os
from pathlib import Path


def raiz() -> Path:
    """Pasta onde fica o .env. Rodando o código-fonte, é a pasta deste arquivo."""
    forcada = os.environ.get("SMOKING_RAIZ", "").strip()
    if forcada:
        return Path(forcada)
    return Path(__file__).resolve().parent


def gravar_env(chave: str, valor: str) -> None:
    """Grava chave=valor no .env e no ambiente do processo."""
    arquivo = raiz() / ".env"
    linhas = arquivo.read_text(encoding="utf-8").splitlines() if arquivo.exists() else []
    feito = False
    for i, linha in enumerate(linhas):
        if linha.split("=", 1)[0].strip() == chave:
            linhas[i] = f"{chave}={valor}"
            feito = True
    if not feito:
        linhas.append(f"{chave}={valor}")
    arquivo.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    os.environ[chave] = valor
