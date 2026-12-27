"""PIX pelo Banco Inter (https://developers.inter.co/references/token).

O token OAuth dura uma hora e sai de POST /oauth/v2/token, com certificado
(mTLS). A cobrança imediata é PUT /pix/v2/cob/{txid}. A consulta é GET no mesmo
txid: ATIVA ainda espera, CONCLUIDA já caiu.
"""

from __future__ import annotations

import json
import os
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal
from io import BytesIO
from pathlib import Path

from fluxo import EnvioErro
from pushinpay import Cobranca

NOME = "Banco Inter"
PRODUCAO = "https://cdpj.partners.bancointer.com.br"
SANDBOX = "https://cdpj-sandbox.partners.uatinter.co"
INTERVALO_CONSULTA = 20
_CENTAVO = Decimal("0.01")
_ESCOPO = "cob.write cob.read pix.read"
_trava = threading.Lock()
_token_em: dict[str, tuple[str, float]] = {}


def _base() -> str:
    if os.environ.get("INTER_SANDBOX", "").strip() == "1":
        return SANDBOX
    return PRODUCAO


def _texto(nome: str) -> str:
    return (os.environ.get(nome) or "").strip().strip('"')


def _arquivo(nome: str) -> Path:
    bruto = _texto(nome)
    caminho = Path(bruto)
    if bruto and not caminho.is_absolute():
        caminho = Path(__file__).resolve().parent / caminho
    return caminho


def configurado() -> bool:
    cert, chave = _arquivo("INTER_CERT"), _arquivo("INTER_KEY")
    return bool(
        _texto("INTER_CLIENT_ID")
        and _texto("INTER_CLIENT_SECRET")
        and _texto("INTER_CHAVE")
        and cert.is_file()
        and chave.is_file()
    )


def _ssl() -> ssl.SSLContext:
    cert, chave = _arquivo("INTER_CERT"), _arquivo("INTER_KEY")
    if not cert.is_file() or not chave.is_file():
        raise EnvioErro("Falta o certificado do Inter (.crt e .key) nas configurações da loja.")
    contexto = ssl.create_default_context()
    senha = _texto("INTER_KEY_SENHA") or None
    try:
        contexto.load_cert_chain(str(cert), str(chave), password=senha)
    except ssl.SSLError as exc:
        raise EnvioErro(
            "O Inter não aceitou o certificado. Confira o .crt, a .key e, se a chave tiver senha, preencha ela."
        ) from exc
    return contexto


def _detalhe(texto: str) -> str:
    try:
        dados = json.loads(texto)
    except ValueError:
        return texto[:200]
    if not isinstance(dados, dict):
        return texto[:200]
    violacoes = dados.get("violacoes") or dados.get("violations") or []
    if isinstance(violacoes, list) and violacoes and isinstance(violacoes[0], dict):
        return str(violacoes[0].get("razao") or violacoes[0].get("reason") or texto)[:200]
    return str(dados.get("detail") or dados.get("message") or dados.get("title") or texto)[:200]


def _http(metodo: str, caminho: str, *, corpo: dict | None = None, form: dict | None = None,
          bearer: str = "") -> dict:
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        tipo = "application/x-www-form-urlencoded"
    elif corpo is not None:
        data = json.dumps(corpo).encode()
        tipo = "application/json"
    else:
        data = None
        tipo = ""
    cabecalhos = {"Accept": "application/json"}
    if tipo:
        cabecalhos["Content-Type"] = tipo
    if bearer:
        cabecalhos["Authorization"] = f"Bearer {bearer}"
    pedido = urllib.request.Request(_base() + caminho, data=data, method=metodo, headers=cabecalhos)
    try:
        with urllib.request.urlopen(pedido, timeout=30, context=_ssl()) as resposta:
            texto = resposta.read().decode("utf-8") or "{}"
    except urllib.error.HTTPError as exc:
        texto = exc.read().decode("utf-8", errors="replace")
        detalhe = _detalhe(texto)
        segredo = _texto("INTER_CLIENT_SECRET")
        if segredo and segredo in detalhe:
            detalhe = "erro"
        if exc.code in (401, 403):
            raise EnvioErro("O Inter recusou o acesso. Confira o Client ID, o Client Secret e o certificado.") from exc
        if exc.code == 429:
            raise EnvioErro("O Inter pediu para esperar (muitas consultas).") from exc
        raise EnvioErro(f"O Inter respondeu {exc.code}: {detalhe}") from exc
    except EnvioErro:
        raise
    except OSError as exc:
        raise EnvioErro("Não consegui falar com o Inter agora.") from exc
    try:
        dados = json.loads(texto)
    except ValueError as exc:
        raise EnvioErro("O Inter respondeu algo que não é JSON.") from exc
    return dados if isinstance(dados, dict) else {}


def _access_token() -> str:
    cliente = _texto("INTER_CLIENT_ID")
    segredo = _texto("INTER_CLIENT_SECRET")
    if not cliente or not segredo:
        raise EnvioErro("Falta o Client ID ou o Client Secret do Inter nas configurações da loja.")
    agora = time.time()
    with _trava:
        guardado = _token_em.get(_base())
        if guardado and guardado[1] > agora + 60:
            return guardado[0]
    dados = _http("POST", "/oauth/v2/token", form={
        "client_id": cliente,
        "client_secret": segredo,
        "grant_type": "client_credentials",
        "scope": _ESCOPO,
    })
    token = str(dados.get("access_token") or "")
    if not token:
        raise EnvioErro("O Inter não devolveu o token. Confira o Client ID, o segredo e os escopos da aplicação.")
    try:
        dura = int(dados.get("expires_in") or 3600)
    except (TypeError, ValueError):
        dura = 3600
    with _trava:
        _token_em[_base()] = (token, time.time() + max(120, dura))
    return token


def _centavos(valor) -> int:
    try:
        return int((Decimal(str(valor)) * 100).quantize(_CENTAVO))
    except Exception:
        return 0


def _situacao(bruto) -> str:
    s = str(bruto or "").upper()
    if s == "CONCLUIDA":
        return "paid"
    if s.startswith("REMOVIDA"):
        return "canceled"
    return "created"


def _copia(dados: dict) -> str:
    return str(dados.get("pixCopiaECola") or dados.get("pixCopiaCola") or "").strip()


def _qr(texto: str) -> bytes:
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


def _expiracao() -> int:
    try:
        import loja

        return max(60, int(loja.PRAZO_PAGAMENTO))
    except Exception:
        return 900


def criar_pix(valor_centavos: int, descricao: str = "") -> Cobranca:
    if valor_centavos < 50:
        raise EnvioErro("O valor mínimo de um PIX é R$ 0,50.")
    chave = _texto("INTER_CHAVE")
    if not chave:
        raise EnvioErro("Falta a chave PIX do Inter (a que recebe o dinheiro) nas configurações da loja.")
    txid = secrets.token_hex(16)
    amount = (Decimal(int(valor_centavos)) / 100).quantize(_CENTAVO)
    dados = _http("PUT", f"/pix/v2/cob/{txid}", bearer=_access_token(), corpo={
        "calendario": {"expiracao": _expiracao()},
        "valor": {"original": format(amount, "f")},
        "chave": chave,
        "solicitacaoPagador": (descricao or "Compra de Robux").strip()[:140],
    })
    copia = _copia(dados)
    if not copia:
        raise EnvioErro("O Inter não devolveu o código PIX. Confira se a chave PIX está ativa na conta.")
    return Cobranca(
        id=str(dados.get("txid") or txid),
        copia_e_cola=copia,
        qr_png=_qr(copia),
        valor_centavos=int(valor_centavos),
        status=_situacao(dados.get("status")),
    )


def consultar(transacao_id: str) -> dict:
    dados = _http("GET", f"/pix/v2/cob/{urllib.parse.quote(transacao_id)}", bearer=_access_token())
    valor = _centavos((dados.get("valor") or {}).get("original"))
    pagador = ""
    fim = ""
    for pix in dados.get("pix") or []:
        if not isinstance(pix, dict):
            continue
        fim = str(pix.get("endToEndId") or fim)
        if str(pix.get("infoPagador") or "").strip():
            pagador = str(pix["infoPagador"]).strip()
        if pix.get("valor"):
            valor = _centavos(pix.get("valor")) or valor
        break
    return {
        "status": _situacao(dados.get("status")),
        "valor_centavos": valor,
        "pagador": pagador,
        "end_to_end": fim,
    }
