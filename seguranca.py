"""PIN do dono e autenticador (2FA / TOTP).

- O PIN fica só como hash (PBKDF2-SHA256 com sal) em dados/seguranca.json.
  O pin.txt antigo é migrado na primeira vez e apagado (o PIN continua o mesmo).
- Primeira vez: define o PIN sem pedir nada.
- Trocar o PIN: precisa do PIN atual OU do código de 6 dígitos do autenticador.
- Autenticador: TOTP padrão (RFC 6238, 30 s, 6 dígitos): Google Authenticator, Authy...
- Erros seguidos: 5 tentativas erradas bloqueiam por 10 minutos.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import threading
import time
from pathlib import Path
from urllib.parse import quote

from fluxo import EnvioErro

RAIZ = Path(__file__).resolve().parent
ARQUIVO = RAIZ / "dados" / "seguranca.json"
PIN_ANTIGO = RAIZ / "pin.txt"
ITERACOES = 200_000
MAX_TENTATIVAS = 5
BLOQUEIO = 10 * 60
EMISSOR = "Smoking Sender"

_trava = threading.RLock()


# ---------------------------------------------------------------- arquivo


def _ler() -> dict:
    try:
        return json.loads(ARQUIVO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gravar(dados: dict) -> None:
    ARQUIVO.parent.mkdir(exist_ok=True)
    temporario = ARQUIVO.with_suffix(".tmp")
    temporario.write_text(json.dumps(dados, indent=2), encoding="utf-8")
    temporario.replace(ARQUIVO)


def _hash(pin: str, sal: bytes) -> str:
    return hashlib.pbkdf2_hmac("sha256", pin.encode("utf-8"), sal, ITERACOES).hex()


def _guardar_pin(dados: dict, pin: str) -> None:
    sal = secrets.token_bytes(16)
    dados["pin_sal"] = sal.hex()
    dados["pin_hash"] = _hash(pin, sal)


def _migrar() -> dict:
    """Leva o PIN do pin.txt (texto puro) para o hash e apaga o arquivo."""
    dados = _ler()
    if dados.get("pin_hash") or not PIN_ANTIGO.exists():
        return dados
    pin = PIN_ANTIGO.read_text(encoding="utf-8").strip()
    if pin:
        _guardar_pin(dados, pin)
        _gravar(dados)
    PIN_ANTIGO.unlink(missing_ok=True)
    return dados


def _validar_formato(pin: str) -> str:
    pin = (pin or "").strip()
    if not pin.isdigit() or not (4 <= len(pin) <= 12):
        raise EnvioErro("O PIN tem que ter de 4 a 12 números.")
    return pin


# ---------------------------------------------------------------- bloqueio


def _checar_bloqueio(dados: dict) -> None:
    ate = float(dados.get("bloqueado_ate") or 0)
    if ate > time.time():
        minutos = int((ate - time.time()) // 60) + 1
        raise EnvioErro(f"Muitas tentativas erradas. Tente de novo em {minutos} min.")


def _errou(dados: dict) -> None:
    dados["tentativas"] = int(dados.get("tentativas") or 0) + 1
    if dados["tentativas"] >= MAX_TENTATIVAS:
        dados["bloqueado_ate"] = time.time() + BLOQUEIO
        dados["tentativas"] = 0
    _gravar(dados)


def _acertou(dados: dict) -> None:
    if dados.get("tentativas") or dados.get("bloqueado_ate"):
        dados["tentativas"] = 0
        dados["bloqueado_ate"] = 0
        _gravar(dados)


# ---------------------------------------------------------------- PIN


def tem_pin() -> bool:
    with _trava:
        return bool(_migrar().get("pin_hash"))


def _confere_pin(dados: dict, pin: str) -> bool:
    if not dados.get("pin_hash"):
        return False
    calculado = _hash((pin or "").strip(), bytes.fromhex(dados["pin_sal"]))
    return hmac.compare_digest(calculado, dados["pin_hash"])


def verificar_pin(pin: str) -> bool:
    """Confere o PIN (usado para confirmar envios). Sem PIN definido, o envio segue."""
    with _trava:
        dados = _migrar()
        if not dados.get("pin_hash"):
            return True
        _checar_bloqueio(dados)
        if _confere_pin(dados, pin):
            _acertou(dados)
            return True
        _errou(dados)
        return False


def definir_pin(novo: str, confirmacao: str, *, pin_atual: str = "", codigo_2fa: str = "") -> str:
    """Primeira vez: só o novo PIN. Depois: precisa do PIN atual ou do código 2FA."""
    with _trava:
        dados = _migrar()
        novo = _validar_formato(novo)
        if novo != (confirmacao or "").strip():
            raise EnvioErro("A confirmação não é igual ao novo PIN.")
        if dados.get("pin_hash"):
            _checar_bloqueio(dados)
            autorizado = False
            if pin_atual and _confere_pin(dados, pin_atual):
                autorizado = True
            elif codigo_2fa and dados.get("totp_ativo") and _confere_totp(dados["totp_segredo"], codigo_2fa):
                autorizado = True
            if not autorizado:
                _errou(dados)
                if not dados.get("totp_ativo") and codigo_2fa and not pin_atual:
                    raise EnvioErro("O autenticador não está ativado. Use o PIN atual.")
                raise EnvioErro("PIN atual ou código do autenticador incorreto.")
            _acertou(dados)
            acao = "trocado"
        else:
            acao = "definido"
        _guardar_pin(dados, novo)
        _gravar(dados)
        return acao


def remover_pin(*, pin_atual: str = "", codigo_2fa: str = "") -> None:
    """Apaga o PIN. O autenticador desliga junto, porque ele depende do PIN."""
    with _trava:
        dados = _migrar()
        if not dados.get("pin_hash"):
            raise EnvioErro("Não há PIN para remover.")
        _checar_bloqueio(dados)
        autorizado = (pin_atual and _confere_pin(dados, pin_atual)) or (
            codigo_2fa and dados.get("totp_ativo") and _confere_totp(dados.get("totp_segredo", ""), codigo_2fa)
        )
        if not autorizado:
            _errou(dados)
            raise EnvioErro("PIN atual ou código do autenticador incorreto.")
        for chave in ("pin_hash", "pin_sal", "totp_segredo", "totp_pendente"):
            dados.pop(chave, None)
        dados["totp_ativo"] = False
        dados["tentativas"] = 0
        dados["bloqueado_ate"] = 0
        _gravar(dados)
        PIN_ANTIGO.unlink(missing_ok=True)


# ---------------------------------------------------------------- autenticador (TOTP)


def _totp(segredo: str, passo: int) -> str:
    chave = base64.b32decode(segredo.upper() + "=" * (-len(segredo) % 8))
    resumo = hmac.new(chave, struct.pack(">Q", passo), hashlib.sha1).digest()
    deslocamento = resumo[-1] & 0x0F
    numero = struct.unpack(">I", resumo[deslocamento:deslocamento + 4])[0] & 0x7FFFFFFF
    return f"{numero % 1_000_000:06d}"


def _confere_totp(segredo: str, codigo: str) -> bool:
    codigo = "".join(c for c in (codigo or "") if c.isdigit())
    if len(codigo) != 6 or not segredo:
        return False
    agora = int(time.time() // 30)
    # aceita o código anterior e o próximo (relógio do celular um pouco fora)
    return any(hmac.compare_digest(_totp(segredo, agora + d), codigo) for d in (-1, 0, 1))


def estado() -> dict:
    with _trava:
        dados = _migrar()
        return {
            "tem_pin": bool(dados.get("pin_hash")),
            "totp_ativo": bool(dados.get("totp_ativo")),
            "totp_pendente": bool(dados.get("totp_pendente")),
            "bloqueado": float(dados.get("bloqueado_ate") or 0) > time.time(),
            "contas": _contas_para_chave(dados),
        }


def preparar_2fa(pin_atual: str) -> dict:
    """Gera a chave nova (ainda não ativa). Só com o PIN atual."""
    with _trava:
        dados = _migrar()
        if not dados.get("pin_hash"):
            raise EnvioErro("Defina o PIN antes de ativar o autenticador.")
        _checar_bloqueio(dados)
        if not _confere_pin(dados, pin_atual):
            _errou(dados)
            raise EnvioErro("PIN incorreto.")
        _acertou(dados)
        segredo = base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")
        dados["totp_pendente"] = segredo
        _gravar(dados)
    conta = quote(f"{EMISSOR}:dono")
    uri = f"otpauth://totp/{conta}?secret={segredo}&issuer={quote(EMISSOR)}&digits=6&period=30"
    return {"chave": segredo, "uri": uri}


def ativar_2fa(codigo: str) -> None:
    """Confirma a chave nova com um código do app: só então o autenticador vale."""
    with _trava:
        dados = _migrar()
        segredo = dados.get("totp_pendente")
        if not segredo:
            raise EnvioErro("Gere a chave do autenticador primeiro.")
        if not _confere_totp(segredo, codigo):
            raise EnvioErro("Código errado. Confira se adicionou a chave certa e o relógio do celular.")
        dados["totp_segredo"] = segredo
        dados["totp_ativo"] = True
        dados.pop("totp_pendente", None)
        _gravar(dados)


def desativar_2fa(*, pin_atual: str = "", codigo_2fa: str = "") -> None:
    with _trava:
        dados = _migrar()
        _checar_bloqueio(dados)
        ok = (pin_atual and _confere_pin(dados, pin_atual)) or (
            codigo_2fa and dados.get("totp_ativo") and _confere_totp(dados.get("totp_segredo", ""), codigo_2fa)
        )
        if not ok:
            _errou(dados)
            raise EnvioErro("PIN atual ou código do autenticador incorreto.")
        _acertou(dados)
        for chave in ("totp_segredo", "totp_pendente"):
            dados.pop(chave, None)
        dados["totp_ativo"] = False
        _gravar(dados)


def _normalizar_chave(chave: str) -> str:
    """Aceita a chave do autenticador ou um link otpauth, e confere que é base32."""
    import re

    achado = re.search(r"secret=([A-Za-z2-7]+)", chave or "", re.I)
    bruto = achado.group(1) if achado else (chave or "")
    limpa = "".join(c for c in bruto.upper() if c in "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    if len(limpa) < 16:
        raise EnvioErro("Cole a chave do autenticador da conta Roblox (a do app, não um código de 6 dígitos).")
    try:
        _totp(limpa, int(time.time() // 30))
    except Exception as exc:
        raise EnvioErro("Essa chave não serve para gerar o código.") from exc
    return limpa


def _nomes_contas() -> dict[str, str]:
    """nome em minúsculas → nome como está no site."""
    import entrega_api

    nomes: dict[str, str] = {}
    try:
        contas = entrega_api.contas() if entrega_api.configurado() else []
    except EnvioErro:
        contas = []
    for conta in contas:
        nome = str(conta.get("nick") or "")
        if nome:
            nomes.setdefault(nome.casefold(), nome)
    return nomes


def _contas_para_chave(dados: dict) -> list[dict]:
    nomes = _nomes_contas()
    chaves = dados.get("chaves_grupo") or {}
    for chave, item in chaves.items():
        nomes.setdefault(chave, item.get("nome") if isinstance(item, dict) else chave)
    return [{"nome": nomes[k], "chave": k in chaves} for k in sorted(nomes, key=str.casefold)]


def _exigir_pin(dados: dict, pin: str) -> None:
    if not dados.get("pin_hash"):
        raise EnvioErro("Defina o PIN antes de salvar a chave.")
    _checar_bloqueio(dados)
    if not _confere_pin(dados, pin):
        _errou(dados)
        raise EnvioErro("PIN incorreto.")
    _acertou(dados)


def salvar_chave_grupo(pin: str, conta: str, chave: str) -> None:
    """Guarda a chave TOTP dessa conta. O pagamento dos grupos dela usa esse código."""
    with _trava:
        dados = _migrar()
        _exigir_pin(dados, pin)
        nomes = _nomes_contas()
        oficial = nomes.get((conta or "").strip().lstrip("@").casefold())
        if not oficial:
            raise EnvioErro("Escolha uma conta do sistema.")
        dados.setdefault("chaves_grupo", {})[oficial.casefold()] = {
            "nome": oficial, "segredo": _normalizar_chave(chave),
        }
        dados.pop("grupo_totp", None)
        _gravar(dados)


def apagar_chave_grupo(pin: str, conta: str) -> None:
    with _trava:
        dados = _migrar()
        _exigir_pin(dados, pin)
        chave = (conta or "").strip().lstrip("@").casefold()
        chaves = dados.get("chaves_grupo") or {}
        if chave not in chaves:
            raise EnvioErro("Essa conta não tem chave salva.")
        chaves.pop(chave, None)
        _gravar(dados)


def codigo_grupo(conta: str) -> str | None:
    """O código de 6 dígitos de agora, da conta dona do grupo que está pagando."""
    with _trava:
        item = (_migrar().get("chaves_grupo") or {}).get((conta or "").casefold())
    segredo = item.get("segredo") if isinstance(item, dict) else ""
    if not segredo:
        return None
    return _totp(segredo, int(time.time() // 30))
