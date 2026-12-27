"""Eclipse Pay (API oficial, https://eclipsepaybr.com/v1).

POST /v1/charges      {amountCents, description}   header Idempotency-Key (UUID)
GET  /v1/charges/{id}                              status: pending | completed | failed | refunded

A chave (ep_live_...) vai no token das configurações da loja. A URL é opcional: vazia usa
https://eclipsepaybr.com/v1. Se alguém apontar a URL para outro endereço (uma rota própria
no padrão PushinPay: POST /pix/cashIn), o cliente antigo continua valendo.

A Cloudflare do Eclipse Pay responde 403 "error 1010" ao User-Agent padrão do Python, então
toda chamada vai com um User-Agent de navegador.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
import uuid
from io import BytesIO
from urllib.parse import urlparse

import pix_cliente
from fluxo import EnvioErro
from pushinpay import Cobranca

NOME = "Eclipse Pay"
API = "https://eclipsepaybr.com/v1"
INTERVALO_CONSULTA = 20  # a API aceita 60 consultas por minuto por chave
MINIMO_CENTAVOS = 80
MAXIMO_CENTAVOS = 100000
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
_STATUS = {"completed": "paid", "pending": "created", "failed": "expired", "refunded": "refunded"}


def _base() -> str:
    return (os.environ.get("ECLIPSEPAY_URL") or "").strip()


def _token() -> str:
    return (os.environ.get("ECLIPSEPAY_TOKEN") or "").strip()


def _api_oficial() -> bool:
    """URL vazia ou no domínio do Eclipse Pay: formato oficial. Outra URL: rota própria."""
    base = _base()
    if not base:
        return True
    host = (urlparse(base if "//" in base else "//" + base).hostname or "").casefold()
    return host == "eclipsepaybr.com" or host.endswith(".eclipsepaybr.com")


def _url() -> str:
    base = _base().rstrip("/")
    if not base:
        return API
    if "//" not in base:
        base = "https://" + base
    return base if base.endswith("/v1") else base + "/v1"


def configurado() -> bool:
    return bool(_token()) if _api_oficial() else bool(_base() and _token())


def _pedir(metodo: str, caminho: str, corpo: dict | None = None, chave_idempotencia: str = "") -> dict:
    token = _token()
    if not token:
        raise EnvioErro(f"Falta o token do {NOME} nas configurações da loja.")
    cabecalhos = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
    }
    if chave_idempotencia:
        cabecalhos["Idempotency-Key"] = chave_idempotencia
    pedido = urllib.request.Request(
        _url() + caminho,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        method=metodo,
        headers=cabecalhos,
    )
    try:
        with urllib.request.urlopen(pedido, timeout=25) as resposta:
            texto = resposta.read().decode("utf-8") or "{}"
    except urllib.error.HTTPError as exc:
        texto = exc.read().decode("utf-8", errors="replace")
        if "1010" in texto or "browser_signature_banned" in texto:
            raise EnvioErro(f"O {NOME} bloqueou a conexão antes de gerar o PIX. Nada foi cobrado.") from exc
        codigo, detalhe = "", texto[:200]
        try:
            dados = json.loads(texto)
            if isinstance(dados, dict):
                codigo = str(dados.get("code") or "")
                detalhe = str(dados.get("message") or detalhe)
        except ValueError:
            pass
        if exc.code == 401 or codigo == "INVALID_API_KEY":
            raise EnvioErro(f"O {NOME} recusou o token (confira nas configurações da loja).") from exc
        if codigo in ("KYC_REQUIRED", "ACCOUNT_BLOCKED", "API_ACCESS_REVOKED"):
            raise EnvioErro(f"O {NOME} não liberou a conta ({codigo}). Fale com o suporte deles.") from exc
        if exc.code == 403:
            raise EnvioErro(f"A chave do {NOME} não tem permissão para cobranças ({codigo or '403'}).") from exc
        if exc.code == 429:
            raise EnvioErro(f"O {NOME} pediu para esperar (muitas consultas).") from exc
        raise EnvioErro(f"O {NOME} respondeu {exc.code}: {detalhe}") from exc
    except OSError as exc:
        raise EnvioErro(f"Não consegui falar com o {NOME} agora.") from exc
    dados = json.loads(texto)
    if not isinstance(dados, dict):
        raise EnvioErro(f"O {NOME} devolveu uma resposta inesperada.")
    return dados


def _qr_local(texto: str) -> bytes:
    if not texto:
        return b""
    try:
        import qrcode
    except ImportError:
        return b""
    codigo = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=8, border=2)
    codigo.add_data(texto)
    codigo.make(fit=True)
    buf = BytesIO()
    codigo.make_image(fill_color="black", back_color="white").save(buf, format="PNG")
    return buf.getvalue()


def criar_pix(valor_centavos: int, descricao: str = "") -> Cobranca:
    if not _api_oficial():
        return pix_cliente.criar(_base(), _token(), valor_centavos, descricao, nome=NOME)
    if valor_centavos < MINIMO_CENTAVOS:
        raise EnvioErro(f"O valor mínimo de um PIX no {NOME} é R$ 0,80.")
    if valor_centavos > MAXIMO_CENTAVOS:
        raise EnvioErro(f"O {NOME} aceita até R$ 1.000,00 por PIX.")
    corpo: dict = {"amountCents": int(valor_centavos)}
    if descricao:
        corpo["description"] = descricao[:200]
    dados = _pedir("POST", "/charges", corpo, chave_idempotencia=str(uuid.uuid4()))
    codigo = str(dados.get("brCode") or "")
    if not dados.get("id") or not codigo:
        raise EnvioErro(f"O {NOME} não devolveu o código PIX.")
    return Cobranca(
        id=str(dados["id"]),
        copia_e_cola=codigo,
        qr_png=_qr_local(codigo),  # a API pública não devolve a imagem
        valor_centavos=int(dados.get("amountCents") or valor_centavos),
        status=_STATUS.get(str(dados.get("status") or "").lower(), "created"),
    )


def consultar(transacao_id: str) -> dict:
    if not _api_oficial():
        return pix_cliente.consultar(_base(), _token(), transacao_id, nome=NOME)
    dados = _pedir("GET", f"/charges/{transacao_id}")
    pagador = dados.get("payer") if isinstance(dados.get("payer"), dict) else {}
    return {
        "status": _STATUS.get(str(dados.get("status") or "").lower(), "created"),
        "valor_centavos": int(dados.get("amountCents") or 0),
        "pagador": str(pagador.get("name") or ""),
        "end_to_end": str(dados.get("endToEndId") or ""),
    }
