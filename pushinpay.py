"""PIX pela PushinPay (https://api.pushinpay.com.br/api).

- POST /pix/cashIn  {"value": centavos}  -> id, qr_code (copia e cola), qr_code_base64, status
- GET  /transactions/{id}                 -> status: created | paid | canceled | expired

A PushinPay só permite consultar uma cobrança a cada 1 minuto (mais que isso pode
bloquear a conta). Quem chama `consultar` respeita esse intervalo (loja.py).
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

from fluxo import EnvioErro

PRODUCAO = "https://api.pushinpay.com.br/api"
SANDBOX = "https://api-sandbox.pushinpay.com.br/api"
INTERVALO_CONSULTA = 61  # segundos entre consultas da mesma cobrança


@dataclass
class Cobranca:
    id: str
    copia_e_cola: str
    qr_png: bytes
    valor_centavos: int
    status: str


def _base() -> str:
    if os.environ.get("PUSHINPAY_SANDBOX", "").strip() == "1":
        return SANDBOX
    return os.environ.get("PUSHINPAY_URL", PRODUCAO).rstrip("/")


def _token() -> str:
    token = os.environ.get("PUSHINPAY_TOKEN", "").strip()
    if not token:
        raise EnvioErro("Pagamentos desligados: falta o PUSHINPAY_TOKEN no arquivo .env.")
    return token


def configurado() -> bool:
    return bool(os.environ.get("PUSHINPAY_TOKEN", "").strip())


def _pedir(metodo: str, caminho: str, corpo: dict | None = None,
          token: str | None = None, base: str | None = None) -> dict:
    # token/base explícitos são só a venda do bot. A loja de Robux continua no .env.
    autorizado = (token or "").strip() or _token()
    pedido = urllib.request.Request(
        (base or _base()).rstrip("/") + caminho,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        method=metodo,
        headers={
            "Authorization": f"Bearer {autorizado}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(pedido, timeout=25) as resposta:
            texto = resposta.read().decode("utf-8") or "{}"
    except urllib.error.HTTPError as exc:
        texto = exc.read().decode("utf-8", errors="replace")
        try:
            detalhe = json.loads(texto)
            detalhe = detalhe.get("message") or detalhe.get("error") or texto
        except ValueError:
            detalhe = texto[:200]
        detalhe = str(detalhe)
        if autorizado and autorizado in detalhe:
            detalhe = "erro"
        if exc.code == 401:
            aviso = "A PushinPay recusou o pagamento do bot." if token else (
                "A PushinPay recusou o token (confira o PUSHINPAY_TOKEN).")
            raise EnvioErro(aviso) from exc
        if exc.code == 429:
            raise EnvioErro("A PushinPay pediu para esperar (muitas consultas).") from exc
        if exc.code in (500, 502, 503, 504, 520, 521, 522, 523, 524):
            # Fora do ar por instantes (Cloudflare). O PIX continua valendo; a próxima
            # consulta, um minuto depois, confere de novo.
            raise EnvioErro(f"A PushinPay está fora do ar agora ({exc.code}). Confiro de novo em 1 minuto.") from exc
        raise EnvioErro(f"A PushinPay respondeu {exc.code}: {detalhe}") from exc
    except OSError as exc:
        raise EnvioErro("Não consegui falar com a PushinPay agora.") from exc
    dados = json.loads(texto)
    if isinstance(dados, list):  # a PushinPay responde [] quando não acha a transação
        raise EnvioErro("A PushinPay não achou essa cobrança.")
    return dados


def criar_pix(valor_centavos: int, descricao: str = "",
              token: str | None = None, base: str | None = None) -> Cobranca:
    if valor_centavos < 50:
        raise EnvioErro("O valor mínimo de um PIX na PushinPay é R$ 0,50.")
    corpo: dict = {"value": int(valor_centavos)}
    if descricao:
        corpo["description"] = descricao
    dados = _pedir("POST", "/pix/cashIn", corpo, token=token, base=base)
    imagem = str(dados.get("qr_code_base64") or "")
    if "," in imagem:
        imagem = imagem.split(",", 1)[1]
    try:
        png = base64.b64decode(imagem) if imagem else b""
    except ValueError:
        png = b""
    if not dados.get("id") or not dados.get("qr_code"):
        raise EnvioErro("A PushinPay não devolveu o código PIX.")
    return Cobranca(
        id=str(dados["id"]),
        copia_e_cola=str(dados["qr_code"]),
        qr_png=png,
        valor_centavos=int(dados.get("value") or valor_centavos),
        status=str(dados.get("status") or "created"),
    )


def consultar(transacao_id: str, token: str | None = None, base: str | None = None) -> dict:
    """status (created/paid/canceled/expired), valor em centavos e quem pagou."""
    dados = _pedir("GET", f"/transactions/{transacao_id}", token=token, base=base)
    try:
        valor = int(str(dados.get("value") or "0"))
    except ValueError:
        valor = 0
    return {
        "status": str(dados.get("status") or "").lower(),
        "valor_centavos": valor,
        "pagador": dados.get("payer_name") or "",
        "end_to_end": dados.get("end_to_end_id") or "",
    }
