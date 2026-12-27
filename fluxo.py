"""Regras do envio de Robux. Nada aqui mexe na tela."""
from __future__ import annotations
import re


class EnvioErro(Exception):
    """O envio parou antes de concluir. A mensagem pode ir para o Discord."""


class DestinatarioLimitado(EnvioErro):
    """A Roblox recusou: esse destinatário não pode receber a quantia agora.

    A recusa é definitiva para este nick (não é "resultado incerto"): nada saiu nesta
    tentativa. Quem pediu o envio pode informar outro nick para receber a mesma quantia.
    `quantidade` é o que ainda falta enviar (já descontado o que saiu em partes anteriores).
    """

    codigo = "limite_destinatario"

    def __init__(
        self, nick: str, quantidade: int, *, enviado: int = 0, mensagem: str = ""
    ) -> None:
        self.nick = nick.strip().lstrip("@")
        self.quantidade = quantidade
        self.enviado = enviado
        if not mensagem:
            partes: list[str] = []
            if enviado:
                partes.append(f"Já saíram {enviado} Robux para @{self.nick}.")
            partes.append(
                f"@{self.nick} não pode receber {quantidade} Robux agora "
                "(limite da Roblox). Nada foi enviado nesta tentativa."
            )
            partes.append("Informe outro nick para receber essa quantia.")
            mensagem = " ".join(partes)
        super().__init__(mensagem)


ENVIO_MINIMO = 10


def validar(nick: str, quantidade: int, minimo: int = ENVIO_MINIMO, maximo: int = 10_000) -> tuple[str, int]:
    nick = nick.strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{3,20}", nick):
        raise EnvioErro(
            "O nick precisa ser o username do Roblox: 3 a 20 letras, números ou _."
        )
    if isinstance(quantidade, bool) or not isinstance(quantidade, int):
        raise EnvioErro("A quantidade precisa ser um número inteiro de Robux.")
    if quantidade < minimo or quantidade > maximo:
        raise EnvioErro(f"A quantidade tem que ficar entre {minimo} e {maximo} Robux.")
    return nick, quantidade


def ler_lista_envios(texto: str, limite: int, minimo: int = ENVIO_MINIMO, maximo: int = 10_000) -> list[tuple[int, str, int]]:
    """Lê um username e uma quantidade por linha, preservando a numeração original."""
    if not isinstance(texto, str) or len(texto) > 4000:
        raise EnvioErro("A lista precisa ser um texto de até 4.000 caracteres.")
    envios = []
    for numero, linha in enumerate(texto.splitlines(), 1):
        campos = linha.split()
        if not campos:
            continue
        if len(campos) != 2 or not re.fullmatch(r"[0-9]+|[0-9]{1,3}(?:\.[0-9]{3})+", campos[1]):
            raise EnvioErro(f"Linha {numero}: use o formato username quantidade, ex.: nick1 500.")
        if len(envios) == limite:
            raise EnvioErro(f"Use no máximo {limite} linhas por lista.")
        try:
            nick, quantidade = validar(campos[0], int(campos[1].replace(".", "")), minimo, maximo)
        except EnvioErro as exc:
            raise EnvioErro(f"Linha {numero}: {exc}") from exc
        envios.append((numero, nick, quantidade))
    if not envios:
        raise EnvioErro("Digite pelo menos um username e uma quantidade.")
    return envios
