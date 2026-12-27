"""Backup e restauração das configurações e dados do bot.

Gera uma pasta com cópia do .env, cookies.txt, dados/ e configs; e restaura de
uma pasta dessas. Logs ficam de fora. Antes de restaurar, guarda o estado atual
numa pasta de segurança, para o caso de você querer voltar.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from fluxo import EnvioErro

# o que entra no backup (o que existir); dados/ guarda pedidos, preços e carteiras
# keyauth_app.json fica de fora: restaurar esse arquivo trocava o aplicativo da licença.
ITENS = [".env", "cookies.txt", "responsaveis.json", "pin.txt", "dados"]
_NAO_RESTAURA = {"keyauth_app.json"}
_CHAVES_LICENCA = {"KEYAUTH_NOME", "KEYAUTH_OWNERID", "KEYAUTH_VERSAO", "KEYAUTH_SELLERKEY"}
_MARCA = "smoking-backup.json"


def _base() -> Path:
    if "__compiled__" in globals() or getattr(sys, "frozen", False):
        return Path(sys.argv[0]).resolve().parent
    return Path(__file__).resolve().parent


def pasta_padrao() -> str:
    return str(_base() / "backups")


def _copiar(origem: Path, destino: Path) -> bool:
    if not origem.exists() or origem.name in _NAO_RESTAURA:
        return False
    if origem.is_dir():
        # dados/sessoes abre as contas e é grande; o bot refaz pelo cookie
        shutil.copytree(origem, destino, dirs_exist_ok=True, ignore=shutil.ignore_patterns("sessoes"))
    else:
        destino.parent.mkdir(parents=True, exist_ok=True)
        if origem.name == ".env":
            _gravar_env_sem_licenca(origem, destino)
        else:
            shutil.copy2(origem, destino)
    return True


def _gravar_env_sem_licenca(origem: Path, destino: Path) -> None:
    """Tira do .env as chaves que apontam a licença para outro aplicativo."""
    linhas = []
    for linha in origem.read_text(encoding="utf-8").splitlines():
        chave = linha.split("=", 1)[0].strip() if "=" in linha and not linha.lstrip().startswith("#") else ""
        if chave in _CHAVES_LICENCA:
            continue
        linhas.append(linha)
    destino.write_text("\n".join(linhas) + ("\n" if linhas else ""), encoding="utf-8")


def gerar(pasta: str) -> dict:
    """Cria pasta/backup-smoking-DATA com cópia dos itens. Devolve o caminho e o que entrou."""
    destino_base = Path(pasta.strip() or pasta_padrao()).expanduser()
    try:
        destino_base.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise EnvioErro(f"Não consegui usar a pasta: {exc}") from None
    nome = "backup-smoking-" + time.strftime("%Y%m%d-%H%M%S")
    destino = destino_base / nome
    destino.mkdir()
    base = _base()
    salvos = []
    for item in ITENS:
        if _copiar(base / item, destino / item):
            salvos.append(item)
    (destino / _MARCA).write_text(
        json.dumps({"quando": time.time(), "itens": salvos,
                    "versao": _ler_versao()}, ensure_ascii=False, indent=2),
        encoding="utf-8")
    return {"pasta": str(destino), "itens": salvos}


def _ler_versao() -> str:
    try:
        return (_base() / "versao.txt").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def inspecionar(pasta: str) -> dict:
    """Vê o que uma pasta de backup tem, para a tela mostrar antes de restaurar."""
    origem = Path(pasta.strip()).expanduser()
    if not origem.is_dir():
        raise EnvioErro("Essa pasta não existe.")
    itens = [i for i in ITENS if (origem / i).exists()]
    if not itens:
        raise EnvioErro("Não achei um backup nessa pasta (sem .env, cookies.txt ou dados).")
    quando = None
    marca = origem / _MARCA
    if marca.exists():
        try:
            quando = json.loads(marca.read_text(encoding="utf-8")).get("quando")
        except (OSError, ValueError):
            quando = None
    return {"itens": itens, "quando": quando}


def restaurar(pasta: str) -> dict:
    """Copia os itens da pasta por cima dos atuais. Guarda o estado de agora antes, por segurança."""
    origem = Path(pasta.strip()).expanduser()
    info = inspecionar(str(origem))  # valida
    base = _base()
    seguranca = base / "logs" / ("antes-de-restaurar-" + time.strftime("%Y%m%d-%H%M%S"))
    seguranca.mkdir(parents=True, exist_ok=True)
    restaurados = []
    for item in info["itens"]:
        if item in _NAO_RESTAURA:
            continue
        atual = base / item
        if atual.exists():
            _copiar(atual, seguranca / item)
        if atual.is_dir():
            shutil.rmtree(atual, ignore_errors=True)
        elif atual.exists():
            atual.unlink()
        _copiar(origem / item, atual)
        restaurados.append(item)
    return {"itens": restaurados, "seguranca": str(seguranca)}
