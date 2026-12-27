"""Escolha do gateway que recebe os pagamentos da loja.

Todos falam a mesma linguagem para a loja: criar_pix / consultar / configurado /
INTERVALO_CONSULTA. O gateway ativo vem do .env (GATEWAY). Trocar é só mudar isso.
"""

from __future__ import annotations

import os

import eclipsepay_gw
import inter_gw
import mercadopago_gw
import pushinpay
import sharpify_gw

# ordem = ordem que aparece no painel
_GATEWAYS: dict[str, tuple[str, object]] = {
    "pushinpay": ("PushinPay", pushinpay),
    "mercadopago": ("Mercado Pago", mercadopago_gw),
    "eclipsepay": ("Eclipse Pay", eclipsepay_gw),
    "sharpify": ("Sharpify", sharpify_gw),
    "inter": ("Banco Inter", inter_gw),
}
PADRAO = "pushinpay"


def nome_ativo() -> str:
    escolhido = (os.environ.get("GATEWAY") or PADRAO).strip().lower()
    return escolhido if escolhido in _GATEWAYS else PADRAO


def _modulo():
    return _GATEWAYS[nome_ativo()][1]


def titulo_ativo() -> str:
    return _GATEWAYS[nome_ativo()][0]


def configurado() -> bool:
    return bool(_modulo().configurado())


def intervalo_consulta() -> int:
    return int(getattr(_modulo(), "INTERVALO_CONSULTA", 61))


def criar_pix(valor_centavos: int, descricao: str = ""):
    return _modulo().criar_pix(valor_centavos, descricao)


def consultar(transacao_id: str) -> dict:
    return _modulo().consultar(transacao_id)


def lista() -> list[dict]:
    """Para o painel: cada gateway, se está configurado e qual está ativo."""
    ativo = nome_ativo()
    return [
        {"id": chave, "titulo": titulo, "configurado": bool(mod.configurado()), "ativo": chave == ativo}
        for chave, (titulo, mod) in _GATEWAYS.items()
    ]
