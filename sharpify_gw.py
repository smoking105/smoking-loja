"""Sharpify: cobrança PIX pela API privada da loja.

POST /api/v1/checkout/payment-link/create  {name, description, amount, gatewayMethod:"PIX"}
GET  /api/v1/checkout/payment-link/get?paymentLinkId=

Credenciais em Configurações > Credenciais de API, com permissão para criar e
consultar link de pagamento. O valor da API é em reais; a loja continua em centavos.
"""

from __future__ import annotations

import base64
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from io import BytesIO

from fluxo import EnvioErro
from pushinpay import Cobranca

NOME = "Sharpify"
API = "https://api.sharpify.com.br"
INTERVALO_CONSULTA = 20
_CENTAVO = Decimal("0.01")


def _id() -> str:
    return (os.environ.get("SHARPIFY_CLIENT_ID") or "").strip()


def _segredo() -> str:
    return (os.environ.get("SHARPIFY_CLIENT_SECRET") or "").strip()


def configurado() -> bool:
    return bool(_id() and _segredo())


def _limpar(texto: str) -> str:
    saida = str(texto or "")
    for segredo in (_id(), _segredo()):
        if segredo:
            saida = saida.replace(segredo, "…")
    return saida[:240]


def _pedir(metodo: str, caminho: str, corpo: dict | None = None) -> dict:
    if not configurado():
        raise EnvioErro("Faltam o Client ID e o Client Secret da Sharpify nas configurações da loja.")
    pedido = urllib.request.Request(
        API + caminho,
        data=json.dumps(corpo).encode() if corpo is not None else None,
        method=metodo,
        headers={
            "x-sharpify-client-id": _id(),
            "x-sharpify-client-secret": _segredo(),
            "Accept": "application/json",
            "Content-Type": "application/json",
            # Sem isso o Cloudflare da Sharpify responde 1010 e o PIX nem é criado.
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        },
    )
    try:
        with urllib.request.urlopen(pedido, timeout=25) as resposta:
            texto = resposta.read().decode("utf-8") or "{}"
    except urllib.error.HTTPError as exc:
        texto = exc.read().decode("utf-8", errors="replace")
        if "1010" in texto or "browser_signature_banned" in texto:
            raise EnvioErro("A Sharpify bloqueou a conexão antes de gerar o PIX. Nada foi cobrado.") from exc
        try:
            detalhe = json.loads(texto)
            erro = detalhe.get("error") if isinstance(detalhe, dict) else None
            if isinstance(erro, dict):
                detalhe = erro.get("message") or erro.get("name") or texto
            elif isinstance(detalhe, dict):
                detalhe = detalhe.get("message") or erro or texto
        except ValueError:
            detalhe = texto[:200]
        detalhe = _limpar(str(detalhe))
        if exc.code in (401, 403):
            raise EnvioErro("A Sharpify recusou as credenciais (confira o Client ID e o Client Secret).") from exc
        if exc.code == 429:
            raise EnvioErro("A Sharpify pediu para esperar (muitas consultas).") from exc
        raise EnvioErro(f"A Sharpify respondeu {exc.code}: {detalhe}") from exc
    except OSError as exc:
        raise EnvioErro("Não consegui falar com a Sharpify agora.") from exc
    try:
        dados = json.loads(texto)
    except ValueError as exc:
        raise EnvioErro("A Sharpify respondeu um formato que não entendi.") from exc
    if isinstance(dados, dict) and dados.get("success") is False:
        detalhe = _limpar(str(dados.get("message") or dados.get("error") or "pedido recusado"))
        raise EnvioErro(f"A Sharpify recusou o pedido: {detalhe}")
    if not isinstance(dados, dict):
        raise EnvioErro("A Sharpify respondeu um formato que não entendi.")
    return dados


def _link(dados: dict) -> dict:
    """A API embrulha o link em data ou paymentLink, às vezes mais de uma vez."""
    atual = dados
    for _ in range(4):
        if not isinstance(atual, dict):
            return {}
        if atual.get("id") and ("status" in atual or "payment" in atual or "pricing" in atual):
            return atual
        interno = atual.get("data")
        if not isinstance(interno, dict):
            interno = atual.get("paymentLink")
        if isinstance(interno, dict):
            atual = interno
            continue
        break
    return atual if isinstance(atual, dict) else {}


def _situacao(bruto) -> str:
    s = str(bruto or "").strip().lower()
    return {
        "approved": "paid", "paid": "paid", "completed": "paid", "succeeded": "paid",
        "pending": "created", "waiting": "created", "created": "created", "processing": "created",
        "cancelled": "canceled", "canceled": "canceled", "failed": "canceled", "refunded": "canceled",
        "expired": "expired",
    }.get(s, s)


def _centavos(link: dict, reserva: int) -> int:
    pagamento = link.get("payment") or {}
    pricing = link.get("pricing") or {}
    for origem in (pricing.get("total"), pagamento.get("amount"), link.get("amount")):
        if origem is None or origem == "":
            continue
        try:
            return int(round(float(origem) * 100))
        except (TypeError, ValueError):
            continue
    return reserva


def _pix(link: dict) -> tuple[str, str]:
    pagamento = link.get("payment") or {}
    gateway = pagamento.get("gateway") or {}
    dados = gateway.get("data") or {}
    code = str(dados.get("code") or "").strip()
    qr = str(dados.get("qrCode") or "").strip()

    def _emv(texto: str) -> bool:
        baixo = texto.lower()
        return texto.startswith("000201") or "br.gov.bcb.pix" in baixo

    if _emv(code):
        return code, qr if qr != code else ""
    if _emv(qr):
        return qr, ""
    return code or qr, qr if qr and qr != code else ""


def _pagador(link: dict) -> str:
    pagamento = link.get("payment") if isinstance(link.get("payment"), dict) else {}
    for bloco in (pagamento, link):
        for chave in ("payerName", "payer_name", "customerName", "buyerName"):
            if bloco.get(chave):
                return str(bloco[chave])
        pessoa = bloco.get("payer") or bloco.get("customer") or {}
        if isinstance(pessoa, dict):
            nome = pessoa.get("name") or " ".join(
                str(x) for x in (pessoa.get("firstName") or pessoa.get("first_name"),
                                 pessoa.get("lastName") or pessoa.get("last_name")) if x)
            if nome.strip():
                return nome.strip()
    return ""


def _png_de_texto(valor: str) -> bytes:
    valor = (valor or "").strip()
    if not valor or valor.startswith("000201"):
        return b""
    if valor.lower().startswith("data:"):
        valor = valor.split(",", 1)[-1]
    if valor.startswith(("http://", "https://")):
        try:
            with urllib.request.urlopen(valor, timeout=15) as resposta:
                bruto = resposta.read()
        except OSError:
            return b""
        if bruto.startswith(b"\x89PNG") or bruto.startswith(b"\xff\xd8"):
            return bruto
        return b""
    try:
        bruto = base64.b64decode(valor, validate=False)
    except (ValueError, TypeError):
        return b""
    if bruto.startswith(b"\x89PNG") or bruto.startswith(b"\xff\xd8"):
        return bruto
    return b""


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
    imagem = codigo.make_image(fill_color="black", back_color="white")
    buf = BytesIO()
    imagem.save(buf, format="PNG")
    return buf.getvalue()


def criar_pix(valor_centavos: int, descricao: str = "") -> Cobranca:
    if valor_centavos < 50:
        raise EnvioErro("O valor mínimo de um PIX é R$ 0,50.")
    nome = (descricao or "Compra de Robux").strip()[:80]
    # O amount é o total da loja. 100 Robux a R$ 5,09 pede 5.09, não o líquido.
    amount = (Decimal(int(valor_centavos)) / 100).quantize(_CENTAVO)
    dados = _pedir("POST", "/api/v1/checkout/payment-link/create", {
        "name": nome,
        "description": nome,
        "amount": float(amount),
        "gatewayMethod": "PIX",
    })
    link = _link(dados)
    copia, qr_bruto = _pix(link)
    if not link.get("id") or not copia:
        raise EnvioErro("A Sharpify não devolveu o código PIX. Confira se o PIX está ativo na loja.")
    # O QR da API vem com margem grande e fica miúdo na caixa. O nosso, do mesmo
    # código, ocupa a caixa inteira.
    png = _qr_local(copia) or _png_de_texto(qr_bruto)
    return Cobranca(
        id=str(link["id"]),
        copia_e_cola=copia,
        qr_png=png,
        valor_centavos=int(valor_centavos),
        status=_situacao(link.get("status")),
    )


def consultar(transacao_id: str) -> dict:
    caminho = "/api/v1/checkout/payment-link/get?paymentLinkId=" + urllib.parse.quote(str(transacao_id), safe="")
    link = _link(_pedir("GET", caminho))
    pagamento = link.get("payment") or {}
    return {
        "status": _situacao(link.get("status")),
        "valor_centavos": _centavos(link, 0),
        "pagador": _pagador(link),
        "end_to_end": str(pagamento.get("id") or link.get("id") or ""),
    }
