"""Leva junto a lista de autoridades certificadoras, para o https não depender só do Windows.

O Windows só baixa uma raiz quando um programa dele precisa; o Python não provoca isso. Num PC
recém-instalado falta a raiz do GitHub e a atualização falha com CERTIFICATE_VERIFY_FAILED.
A lista do certifi é SOMADA à do Windows, e a verificação continua ligada.

Precisa ser chamado antes de importar aiohttp e discord: eles montam o contexto ao carregar.
"""

from __future__ import annotations

import os


def preparar() -> str:
    """Devolve o arquivo em uso, ou "" se seguir só com os certificados do Windows."""
    escolhido = os.environ.get("SSL_CERT_FILE", "")
    if escolhido and os.path.isfile(escolhido):
        return escolhido
    try:
        import certifi

        arquivo = certifi.where()
    except Exception:  # noqa: BLE001 - sem o pacote, fica como sempre foi
        return ""
    if not os.path.isfile(arquivo):
        return ""
    os.environ["SSL_CERT_FILE"] = arquivo
    return arquivo
