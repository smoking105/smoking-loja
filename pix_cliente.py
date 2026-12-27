"""Cliente PIX no padrão PushinPay (POST /pix/cashIn, GET /transactions/{id}).

A maioria dos gateways brasileiros de PIX (inclusive o Eclipse Pay) copia esse
formato. Quem usa passa a URL base e o token do gateway.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request

from fluxo import EnvioErro
from pushinpay import Cobranca


def _pedir(base: str, token: str, metodo: str, caminho: str, corpo: dict | None = None, *, nome: str) -> dict:
    if not base:
        raise EnvioErro(f"Falta a URL do {nome} nas configurações da loja.")
    if not token:
        raise EnvioErro(f"Falta o token do {nome} nas configurações da loja.")
    pedido = urllib.request.Request(
        base.rstrip("/") + caminho,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        method=metodo,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "Content-Type": "application/json",
            # Sem um User-Agent de navegador a Cloudflare do gateway responde 403 (erro 1010).
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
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
        if exc.code == 401:
            raise EnvioErro(f"O {nome} recusou o token (confira nas configurações da loja).") from exc
        if exc.code == 429:
            raise EnvioErro(f"O {nome} pediu para esperar (muitas consultas).") from exc
        raise EnvioErro(f"O {nome} respondeu {exc.code}: {detalhe}") from exc
    except OSError as exc:
        raise EnvioErro(f"Não consegui falar com o {nome} agora.") from exc
    dados = json.loads(texto)
    if isinstance(dados, list):
        raise EnvioErro(f"O {nome} não achou essa cobrança.")
    return dados


def criar(base: str, token: str, valor_centavos: int, descricao: str = "", *, nome: str) -> Cobranca:
    if valor_centavos < 50:
        raise EnvioErro("O valor mínimo de um PIX é R$ 0,50.")
    corpo: dict = {"value": int(valor_centavos)}
    if descricao:
        corpo["description"] = descricao
    dados = _pedir(base, token, "POST", "/pix/cashIn", corpo, nome=nome)
    imagem = str(dados.get("qr_code_base64") or "")
    if "," in imagem:
        imagem = imagem.split(",", 1)[1]
    try:
        png = base64.b64decode(imagem) if imagem else b""
    except ValueError:
        png = b""
    if not dados.get("id") or not dados.get("qr_code"):
        raise EnvioErro(f"O {nome} não devolveu o código PIX.")
    return Cobranca(
        id=str(dados["id"]),
        copia_e_cola=str(dados["qr_code"]),
        qr_png=png,
        valor_centavos=int(dados.get("value") or valor_centavos),
        status=str(dados.get("status") or "created").lower(),
    )


def consultar(base: str, token: str, transacao_id: str, *, nome: str) -> dict:
    dados = _pedir(base, token, "GET", f"/transactions/{transacao_id}", nome=nome)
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
