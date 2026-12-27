"""Contas que ficaram no cookies.txt das versões antigas do bot.

As contas agora moram no Smoking Delivery. Nada sai deste PC sozinho: só quando o dono clica em
"Enviar minhas contas para o site". O cookies.txt não é apagado.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import entrega_api
from fluxo import EnvioErro

RAIZ = Path(__file__).resolve().parent
COOKIES = RAIZ / "cookies.txt"
RESPONSAVEIS = RAIZ / "responsaveis.json"
ENVIADAS = RAIZ / "logs" / "contas_enviadas.json"
POR_VEZ = 5  # o site confere cada cookie na Roblox: lote pequeno não estoura o tempo


def limpar_cookie(texto: str) -> str:
    texto = str(texto or "").strip()
    return texto.split("=", 1)[1].strip() if texto.lower().startswith(".roblosecurity=") else texto


def separar(texto: str) -> list[str]:
    """Um cookie por linha, sem comentário e sem repetir."""
    linhas = (limpar_cookie(linha) for linha in str(texto or "").splitlines() if not linha.strip().startswith("#"))
    return list(dict.fromkeys(c for c in linhas if c))


def _marca(cookie: str) -> str:
    return hashlib.sha256(cookie.encode()).hexdigest()[:24]


def _enviadas() -> set[str]:
    try:
        return set(json.loads(ENVIADAS.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def pendentes() -> list[str]:
    try:
        cookies = separar(COOKIES.read_text(encoding="utf-8"))
    except OSError:
        return []
    ja = _enviadas()
    return [c for c in cookies if _marca(c) not in ja]


def mandar(cookies: list[str]) -> dict:
    """Cadastra no site, na conta da chave da API. Devolve quantas entraram e os motivos das outras."""
    entrou, motivos, boas = 0, [], []
    for i in range(0, len(cookies), POR_VEZ):
        lote = cookies[i:i + POR_VEZ]
        r = entrega_api.chamar("POST", "/tasks/plus/add-cookies", {"cookies": lote}, prazo=120) or {}
        falhas = set(r.get("falhas") or [])
        entrou += int(r.get("added") or 0)
        motivos += [str(e) for e in r.get("errors") or [] if str(e) not in motivos]
        boas += [c for n, c in enumerate(lote) if n not in falhas]
        ENVIADAS.parent.mkdir(parents=True, exist_ok=True)
        ENVIADAS.write_text(json.dumps(sorted(_enviadas() | {_marca(c) for c in boas})), encoding="utf-8")
    entrega_api.esquecer()
    return {"entrou": entrou, "falhou": len(cookies) - len(boas), "motivos": motivos[:5]}


def enviar_para_o_site() -> dict:
    """As contas do cookies.txt e os responsáveis já cadastrados para as contas de menor."""
    cookies = pendentes()
    if not cookies:
        raise EnvioErro("Não há conta nova no cookies.txt para enviar.")
    r = mandar(cookies)
    try:
        dados = json.loads(RESPONSAVEIS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        dados = {}
    r["responsaveis"] = 0
    for nome, item in (dados.items() if isinstance(dados, dict) else ()):
        if not isinstance(item, dict) or not item.get("cookie"):
            continue
        conta = str(item.get("nome") or nome)
        try:
            entrega_api.definir_responsavel(conta, item["cookie"])
            r["responsaveis"] += 1
        except EnvioErro as exc:
            r["motivos"].append(f"Responsável de {conta}: {exc}")
    return r
