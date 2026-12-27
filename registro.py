"""Registro completo do envio em logs/envio.log e no terminal."""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parent / "logs" / "envio.log"
_FORMATO = logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S")


_trava = threading.Lock()


def ativar() -> logging.Logger:
    logger = logging.getLogger("envio")
    if logger.handlers:
        return logger
    with _trava:  # duas filas começando juntas não podem criar dois registros (linhas em dobro)
        return _criar(logger)


def _criar(logger: logging.Logger) -> logging.Logger:
    ARQUIVO.parent.mkdir(exist_ok=True)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    if logger.handlers:
        return logger
    arquivo = logging.FileHandler(ARQUIVO, encoding="utf-8")
    arquivo.setFormatter(_FORMATO)
    logger.addHandler(arquivo)
    if sys.stdout is not None:
        tela = logging.StreamHandler(sys.stdout)
        tela.setFormatter(_FORMATO)
        logger.addHandler(tela)
    return logger


def passo(mensagem: str) -> None:
    ativar().info(mensagem)


def falha(mensagem: str) -> None:
    ativar().exception(mensagem)
