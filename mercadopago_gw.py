"""Mercado Pago: cobrança PIX pela API oficial.

- POST /v1/payments  {transaction_amount, description, payment_method_id:"pix", payer:{email}}
    -> id, status, point_of_interaction.transaction_data.{qr_code, qr_code_base64}
- GET  /v1/payments/{id} -> status: pending | approved | cancelled | rejected ...
Precisa do Access Token (produção) da conta Mercado Pago.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
import uuid

from fluxo import EnvioErro
from pushinpay import Cobranca

NOME = "Mercado Pago"
API = "https://api.mercadopago.com"
INTERVALO_CONSULTA = 20  # o Mercado Pago permite consultar com mais frequência


def _token() -> str:
    token = (os.environ.get("MERCADOPAGO_TOKEN") or "").strip()
    if not token:
        raise EnvioErro("Falta o token do Mercado Pago nas configurações da loja.")
    return token


def configurado() -> bool:
    return bool((os.environ.get("MERCADOPAGO_TOKEN") or "").strip())


def _pedir(metodo: str, caminho: str, corpo: dict | None = None, extras: dict | None = None) -> dict:
    cabecalhos = {"Authorization": f"Bearer {_token()}", "Accept": "application/json",
                  "Content-Type": "application/json"}
    if extras:
        cabecalhos.update(extras)
    pedido = urllib.request.Request(
        API + caminho,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        method=metodo, headers=cabecalhos)
    try:
        with urllib.request.urlopen(pedido, timeout=25) as resposta:
            return json.loads(resposta.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        texto = exc.read().decode("utf-8", errors="replace")
        try:
            detalhe = json.loads(texto)
            detalhe = detalhe.get("message") or detalhe.get("error") or texto
        except ValueError:
            detalhe = texto[:200]
        if exc.code in (401, 403):
            raise EnvioErro("O Mercado Pago recusou o token (confira nas configurações da loja).") from exc
        if exc.code == 429:
            raise EnvioErro("O Mercado Pago pediu para esperar (muitas consultas).") from exc
        raise EnvioErro(f"O Mercado Pago respondeu {exc.code}: {detalhe}") from exc
    except OSError as exc:
        raise EnvioErro("Não consegui falar com o Mercado Pago agora.") from exc


def _situacao(bruto) -> str:
    """Normaliza para o mesmo vocabulário dos outros gateways."""
    s = str(bruto or "").lower()
    return {
        "approved": "paid", "authorized": "paid",
        "pending": "created", "in_process": "created", "in_mediation": "created",
        "rejected": "canceled", "cancelled": "canceled", "refunded": "canceled",
        "charged_back": "canceled",
    }.get(s, s)


def criar_pix(valor_centavos: int, descricao: str = ""):
    if valor_centavos < 50:
        raise EnvioErro("O valor mínimo de um PIX é R$ 0,50.")
    email = (os.environ.get("MERCADOPAGO_EMAIL") or "").strip() or "comprador@email.com"
    corpo = {
        "transaction_amount": round(valor_centavos / 100, 2),
        "description": descricao or "Compra de Robux",
        "payment_method_id": "pix",
        "payer": {"email": email},
    }
    dados = _pedir("POST", "/v1/payments", corpo, {"X-Idempotency-Key": str(uuid.uuid4())})
    poi = (dados.get("point_of_interaction") or {}).get("transaction_data") or {}
    copia = str(poi.get("qr_code") or "")
    imagem = str(poi.get("qr_code_base64") or "")
    try:
        png = base64.b64decode(imagem) if imagem else b""
    except ValueError:
        png = b""
    if not dados.get("id") or not copia:
        raise EnvioErro("O Mercado Pago não devolveu o código PIX.")
    return Cobranca(
        id=str(dados["id"]),
        copia_e_cola=copia,
        qr_png=png,
        valor_centavos=int(round(float(dados.get("transaction_amount") or valor_centavos / 100) * 100)),
        status=_situacao(dados.get("status")),
    )


def consultar(transacao_id: str) -> dict:
    dados = _pedir("GET", f"/v1/payments/{transacao_id}")
    try:
        valor = int(round(float(dados.get("transaction_amount") or 0) * 100))
    except (ValueError, TypeError):
        valor = 0
    pagador = dados.get("payer") or {}
    nome = " ".join(x for x in (pagador.get("first_name"), pagador.get("last_name")) if x)
    return {
        "status": _situacao(dados.get("status")),
        "valor_centavos": valor,
        "pagador": nome,
        "end_to_end": str(dados.get("id") or ""),
    }
