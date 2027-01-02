"""Bot do Discord na DM. Só o dono usa o /enviar."""

from __future__ import annotations

import atexit
import asyncio
import collections
import functools
import io
import itertools
import json
import logging
import os
import re
import sys
import urllib.request
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import certificados

certificados.preparar()  # antes do aiohttp e do discord, que montam o https ao carregar

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from emojis import NOMES, assinatura, imagens
from fluxo import DestinatarioLimitado, EnvioErro, validar
import entrega_api

def _pasta() -> Path:
    """Pasta do programa. No .exe é a pasta do SmokingSender, não a do código compilado."""
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return Path(sys.argv[0]).resolve().parent
    return Path(__file__).resolve().parent


PASTA = _pasta()
load_dotenv(PASTA / ".env")

TOKEN = os.environ.get("DISCORD_TOKEN", "").strip()
OWNER_ID = os.environ.get("DISCORD_OWNER_ID", "").strip()
LOGS = PASTA / "logs"
PID = LOGS / "bot.pid"
ROXO = 0x8A00C4
VERDE = 0x2ECC71
VERMELHO = 0xED4245
AMARELO = 0xF59E0B
RESERVA = {
    "plus_envio": "💜",
    "plus_pessoa": "👤",
    "plus_robux": "💎",
    "plus_ok": "✅",
    "plus_nao": "❌",
    "plus_espera": "⏳",
    "plus_fila": "📋",
    "plus_pin": "🔒",
    "plus_conta": "👛",
    "plus_raio": "⚡",
    "loja_carrinho": "🛒",
    "loja_pix": "💠",
    "loja_mais": "➕",
    "loja_menos": "➖",
    "loja_lixo": "🗑️",
    "loja_sacola": "🛍️",
    "loja_calc": "🧮",
    "loja_presente": "🎁",
    "loja_dinheiro": "💵",
    "loja_estoque": "📦",
    "loja_tempo": "⏱️",
    "loja_ok": "✅",
    "loja_robux": "💎",
    "loja_pessoa": "👤",
    "loja_estrela": "⭐",
}
CINZA = 0x5B5B7A
COR_ESTADO = {
    "confirmar": ROXO,
    "fila": CINZA,
    "enviando": ROXO,
    "aguardando_nick": AMARELO,
    "concluido": VERDE,
    "falhou": VERMELHO,
    "cancelado": CINZA,
}
EMOJI: dict[str, str] = dict(RESERVA)


def _marca(nome: str) -> str:
    return EMOJI.get(nome) or RESERVA[nome]


def _quantia(valor: int) -> str:
    return f"{valor:,}".replace(",", ".")


def _pin() -> None:
    """Erro se o PIN ainda não foi definido (painel > Configurações ou /pin)."""
    import seguranca

    if not seguranca.tem_pin():
        raise EnvioErro("Defina o PIN primeiro: use /pin ou o painel (Configurações).")


async def _pin_confere(digitado: str) -> bool:
    import seguranca

    return await asyncio.to_thread(seguranca.verificar_pin, digitado)


def lista_donos(valor: str) -> list[str]:
    """Os IDs de dono guardados em DISCORD_OWNER_ID: vários, separados por vírgula ou espaço.
    O primeiro é o principal (recebe o que vai para um só)."""
    achados: list[str] = []
    for parte in re.split(r"[,;\s]+", str(valor or "")):
        if parte.isdigit() and parte not in achados:
            achados.append(parte)
    return achados


def _dono(interaction: discord.Interaction) -> bool:
    return str(interaction.user.id) in lista_donos(OWNER_ID)


def _pode_trocar_nick(interaction: discord.Interaction, pedido: "_Pedido") -> bool:
    """O dono e a pessoa que recebeu a DM podem informar o novo username."""
    return _dono(interaction) or bool(
        pedido.dm_id and interaction.user.id == pedido.dm_id
    )


def _perfil(nick: str) -> tuple[str, str, str]:
    nick = nick.strip().lstrip("@")
    pedido = urllib.request.Request(
        "https://users.roblox.com/v1/usernames/users",
        data=json.dumps({"usernames": [nick], "excludeBannedUsers": False}).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(pedido, timeout=20) as resposta:
        dados = json.loads(resposta.read().decode("utf-8"))
    lista = dados.get("data") or []
    if not lista:
        raise EnvioErro(f"Não achei o username {nick}.")
    usuario = lista[0]
    nome = str(usuario.get("name") or nick)
    exibicao = str(usuario.get("displayName") or nome)
    foto = urllib.request.Request(
        "https://thumbnails.roblox.com/v1/users/avatar-headshot"
        f"?userIds={usuario['id']}&size=150x150&format=Png&isCircular=false"
    )
    url = ""
    try:
        with urllib.request.urlopen(foto, timeout=20) as resposta:
            miniatura = json.loads(resposta.read().decode("utf-8"))
        url = str((miniatura.get("data") or [{}])[0].get("imageUrl") or "")
    except (OSError, ValueError):
        url = ""
    # A Roblox esconde a foto de algumas contas (estado "Blocked"/"InReview"). A conta existe
    # e recebe Robux normalmente, então o pedido segue e o cartão mostra o ícone de pessoa.
    return discord.utils.escape_markdown(exibicao), nome, url


def _enviando() -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    view.add_item(discord.ui.TextDisplay(f"{_marca('plus_espera')} **Realizando o Envio**"))
    return view


def _aviso(
    cor: int,
    titulo: str,
    corpo: str = "",
    imagens: list[str] | None = None,
) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=cor)
    caixa.add_item(discord.ui.TextDisplay(titulo))
    if corpo:
        caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.large))
        caixa.add_item(discord.ui.TextDisplay(corpo))
    view.add_item(caixa)
    if imagens:
        galeria = discord.ui.MediaGallery()
        for nome in imagens:
            galeria.add_item(media=f"attachment://{nome}")
        view.add_item(galeria)
    return view


def _sem_escape(texto: str) -> str:
    return texto.replace("\\", "")


async def _arquivo_cartao(
    estado: str, exibicao: str, usuario: str, quantidade: int, foto: str, posicao: int | None = None
) -> discord.File:
    """Cartão do envio (imagens.cartao_envio) pronto para anexar como envio.png."""
    import imagens

    png = await asyncio.to_thread(
        imagens.cartao_envio, estado, _sem_escape(exibicao), usuario, quantidade, foto,
        posicao=posicao,
    )
    return discord.File(io.BytesIO(png), filename="envio.png")


def _tela(
    estado: str,
    texto: str,
    *,
    botoes: discord.ui.ActionRow | None = None,
    extras: tuple[str, ...] = (),
    view: discord.ui.LayoutView | None = None,
    imagem: str = "envio.png",
) -> discord.ui.LayoutView:
    """Mensagem no estilo do Bot MM: cartão em imagem, uma linha de texto e os botões."""
    view = view or discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=COR_ESTADO.get(estado, ROXO))
    galeria = discord.ui.MediaGallery()
    galeria.add_item(media=f"attachment://{imagem}")
    caixa.add_item(galeria)
    if texto:
        caixa.add_item(discord.ui.TextDisplay(texto))
    if botoes is not None:
        caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))
        caixa.add_item(botoes)
    view.add_item(caixa)
    if extras:
        comprovantes = discord.ui.MediaGallery()
        for nome in extras:
            comprovantes.add_item(media=f"attachment://{nome}")
        view.add_item(comprovantes)
    return view


def _texto_estado(estado: str, exibicao: str, usuario: str, quantidade: int, posicao: int | None = None, motivo: str = "") -> str:
    valor = f"{_marca('plus_robux')} **{_quantia(quantidade)} Robux**"
    if estado == "confirmar":
        return (
            f"{_marca('plus_pin')} Confirme com o **PIN** para enviar {valor} "
            f"para **{exibicao}** (`@{usuario}`)."
        )
    if estado == "fila":
        return (
            f"{_marca('plus_fila')} **Na fila · posição {posicao}**\n"
            "-# Começa sozinho quando os envios da frente terminarem."
        )
    if estado == "enviando":
        return (
            f"{_marca('plus_raio')} **Enviando agora** {valor} para `@{usuario}`\n"
            "-# Escolhendo as contas, conferindo nick e valor e enviando. Não precisa fazer nada."
        )
    if estado == "aguardando_nick":
        ja = ""
        if motivo.startswith("Já saíram"):
            ja = motivo.split(".", 1)[0] + ". "
        return (
            f"{_marca('plus_espera')} **Outro nick** · `@{usuario}` está com o limite diário ou mensal atingido\n"
            f"-# {ja}Não pode receber {valor} agora. Nada foi enviado. Informe outro username no botão."
        )
    if estado == "concluido":
        return (
            f"{_marca('plus_ok')} **Envio concluído** · {valor} para `@{usuario}`\n"
            "-# A pessoa ainda precisa aceitar a transferência no Roblox."
        )
    if estado == "falhou":
        return f"{_marca('plus_nao')} **Não enviei** · `@{usuario}`\n>>> {motivo[:1500]}"
    return f"{_marca('plus_nao')} **Envio cancelado.** Nada foi enviado."


class FormularioPin(discord.ui.Modal, title="PIN"):
    campo = discord.ui.Label(
        text="Insira o PIN",
        component=discord.ui.TextInput(
            placeholder="Insira o PIN",
            required=True,
            max_length=32,
            style=discord.TextStyle.short,
        ),
    )

    def __init__(self, menu: MenuConfirmacao) -> None:
        super().__init__()
        self.menu = menu

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _dono(interaction):
            await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
            return
        digitado = str(self.campo.component.value or "").strip()
        try:
            certo = await _pin_confere(digitado)
        except EnvioErro as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        if not certo:
            await interaction.response.send_message("PIN incorreto.", ephemeral=True)
            return
        # Verifica e marca sem nenhum await no meio: dois formulários de PIN enviados
        # quase juntos não viram duas transferências.
        if self.menu._encerrado:
            await interaction.response.send_message(
                "Esse envio já foi confirmado ou cancelado.", ephemeral=True
            )
            return
        self.menu._encerrado = True
        await _enfileirar(interaction, self.menu)


class MenuConfirmacao(discord.ui.LayoutView):
    def __init__(self, exibicao: str, usuario: str, quantidade: int, foto: str) -> None:
        super().__init__(timeout=None)
        self.exibicao = exibicao
        self.usuario = usuario
        self.quantidade = quantidade
        self.foto = foto
        self._encerrado = False
        linha = discord.ui.ActionRow()
        confirmar = discord.ui.Button(
            label="Confirmar",
            style=discord.ButtonStyle.success,
            emoji=_marca("plus_ok"),
        )
        cancelar = discord.ui.Button(
            label="Cancelar",
            style=discord.ButtonStyle.danger,
            emoji=_marca("plus_nao"),
        )
        confirmar.callback = self._confirmar
        cancelar.callback = self._cancelar
        linha.add_item(confirmar)
        linha.add_item(cancelar)
        _tela(
            "confirmar",
            _texto_estado("confirmar", exibicao, usuario, quantidade),
            botoes=linha,
            view=self,
        )

    async def arquivo(self, estado: str = "confirmar") -> discord.File:
        return await _arquivo_cartao(estado, self.exibicao, self.usuario, self.quantidade, self.foto)

    def parar(self) -> None:
        self._encerrado = True
        self.stop()

    def reabrir(self) -> None:
        """O Discord recusou a confirmação e nada foi enfileirado: os botões voltam a valer."""
        self._encerrado = False

    async def _cancelar(self, interaction: discord.Interaction) -> None:
        if not _dono(interaction):
            await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
            return
        if self._encerrado:
            await interaction.response.send_message(
                "Esse envio já foi confirmado ou cancelado.", ephemeral=True
            )
            return
        self.parar()
        arquivo = await self.arquivo("cancelado")
        await interaction.response.edit_message(
            view=_tela("cancelado", _texto_estado("cancelado", self.exibicao, self.usuario, self.quantidade)),
            attachments=[arquivo],
        )

    async def _confirmar(self, interaction: discord.Interaction) -> None:
        if not _dono(interaction):
            await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
            return
        if self._encerrado:
            await interaction.response.send_message(
                "Esse envio já foi confirmado ou cancelado.", ephemeral=True
            )
            return
        import seguranca

        sem_pin = not await asyncio.to_thread(seguranca.tem_pin)
        if self._encerrado:
            await interaction.response.send_message(
                "Esse envio já foi confirmado ou cancelado.", ephemeral=True
            )
            return
        if sem_pin:
            self._encerrado = True
            await _enfileirar(interaction, self)
            return
        try:
            _pin()
        except EnvioErro as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_modal(FormularioPin(self))


# ---------------------------------------------------------------- fila de envios
# Um envio por vez, na ordem em que o PIN foi aceito. O mouse e a janela do Roblox
# só servem a um pedido; os outros esperam aqui e veem a posição atualizada.


@dataclass(eq=False)
class _Pedido:
    interaction: discord.Interaction | None  # None = pedido feito pelo painel
    usuario: str
    exibicao: str
    quantidade: int
    mensagem: discord.Message | None = None
    origem: str = "discord"
    foto: str = ""
    dm_id: int = 0  # quem recebeu a DM pedindo outro nick (painel ou /enviar)
    id: int = field(default_factory=lambda: next(_contador))
    estado: str = "na fila"  # na fila | enviando | aguardando_nick | concluido | falhou
    resultado: str = ""
    erro_codigo: str = ""  # limite_destinatario = pode seguir para outro nick
    criado: float = field(default_factory=time.time)
    terminado: float = 0.0
    prints: list = field(default_factory=list)
    ao_comecar: object = None  # async (pedido) -> None
    ao_terminar: object = None  # async (pedido) -> None
    ao_sair: object = None  # (total) -> None, tudo o que esta entrega já enviou (na thread do envio)
    codigo: str = ""  # código da entrega no site; o da loja é fixo por item

    def resumo(self) -> dict:
        return {
            "id": self.id,
            "usuario": self.usuario,
            "exibicao": self.exibicao,
            "quantidade": self.quantidade,
            "origem": self.origem,
            "estado": self.estado,
            "resultado": self.resultado,
            "erro_codigo": self.erro_codigo,
            "criado": self.criado,
            "terminado": self.terminado,
            "prints": [Path(p).name for p in self.prints],
        }


_contador = itertools.count(1)
_historico: collections.deque[_Pedido] = collections.deque(maxlen=40)


_fila: asyncio.Queue[_Pedido] = asyncio.Queue()
_esperando: list[_Pedido] = []
_atuais: list[_Pedido] = []  # pedidos sendo enviados agora (um por fila)
_trabalhadores: list[asyncio.Task] = []


def _reserva_da_fila() -> int:
    """Robux dos envios feitos à mão (/enviar e painel). Os da loja já contam no pedido deles."""
    abertos = [*_esperando, *_atuais, *(p for p in list(_historico) if p.estado == "aguardando_nick")]
    return sum(p.quantidade for p in {id(p): p for p in abertos}.values() if p.origem != "loja")


ENTREGAS_JUNTAS = 8  # o site tem a fila dele; aqui é só acompanhar
_executor = ThreadPoolExecutor(ENTREGAS_JUNTAS, thread_name_prefix="entrega")


def _filas_de_envio() -> int:
    return ENTREGAS_JUNTAS


async def _cartao_pedido(
    pedido: _Pedido, estado: str, *, posicao: int | None = None, motivo: str = "",
    prints: list[Path] | None = None,
) -> dict:
    """Campos (view + anexos) para mostrar o pedido num estado."""
    arquivos = [
        await _arquivo_cartao(
            estado, pedido.exibicao, pedido.usuario, pedido.quantidade, pedido.foto, posicao
        )
    ]
    nomes: list[str] = []
    for indice, caminho in enumerate(prints or [], start=1):
        nome = "transacoes.png" if len(prints) == 1 else f"transacoes-{indice}.png"
        arquivos.append(discord.File(caminho, filename=nome))
        nomes.append(nome)
    texto = _texto_estado(
        estado, pedido.exibicao, pedido.usuario, pedido.quantidade, posicao, motivo
    )
    return {"view": _tela(estado, texto, extras=tuple(nomes)), "attachments": arquivos}


async def _mostrar_estado(pedido: _Pedido, estado: str, **opcoes) -> None:
    if pedido.interaction is None:
        return  # pedido do painel: não gera imagem à toa
    await _mostrar(pedido, **await _cartao_pedido(pedido, estado, **opcoes))


async def _mostrar(pedido: _Pedido, **campos) -> None:
    """Edita a mensagem do pedido. O token da interação vence em 15 min; aí edita a
    mensagem direto e, se nem isso der, manda uma mensagem nova na DM."""
    if pedido.interaction is None:
        return  # pedido do painel: o painel lê o estado direto da fila
    # O discord.py fecha os arquivos ao tentar enviar. Cada tentativa leva uma cópia nova,
    # senão a segunda dá "I/O operation on closed file" e o aviso nunca chega.
    brutos: list[tuple[bytes, str, str | None]] = []
    for arq in campos.get("attachments") or []:
        arq.fp.seek(0)
        brutos.append((arq.fp.read(), arq.filename, getattr(arq, "description", None)))

    def _tentativa(chave: str = "attachments") -> dict:
        novos = dict(campos)
        novos.pop("attachments", None)
        if brutos:
            novos[chave] = [
                discord.File(io.BytesIO(dados), filename=nome, description=descricao)
                for dados, nome, descricao in brutos
            ]
        return novos

    try:
        await pedido.interaction.edit_original_response(**_tentativa())
        return
    except discord.HTTPException:
        pass
    if pedido.mensagem is not None:
        try:
            await pedido.mensagem.edit(**_tentativa())
            return
        except discord.HTTPException:
            pass
    try:
        await pedido.interaction.user.send(**_tentativa("files"))
    except discord.HTTPException:
        logging.getLogger("bot").exception(
            "Fila: não consegui avisar o resultado de @%s.", pedido.usuario
        )


async def _atualizar_posicoes() -> None:
    for posicao, pedido in enumerate(list(_esperando), start=1):
        await _mostrar_estado(pedido, "fila", posicao=posicao)


async def _enfileirar(interaction: discord.Interaction, menu: MenuConfirmacao) -> None:
    from registro import passo

    # Responde antes de qualquer trabalho: o Discord só espera 3 s, e num PC ocupado a
    # imagem do cartão estourava esse prazo. Aí o pedido ficava preso na lista de espera
    # sem nunca ser enviado.
    try:
        await interaction.response.defer()
    except discord.HTTPException:
        menu.reabrir()
        passo(f"Discord: o clique para @{menu.usuario} chegou tarde demais. Nada entrou na fila.")
        return
    menu.parar()
    pedido = _Pedido(
        interaction, menu.usuario, menu.exibicao, menu.quantidade, foto=menu.foto
    )
    ocupado = len(_atuais) >= _filas_de_envio() or bool(_esperando)
    _esperando.append(pedido)
    posicao = len(_esperando)
    campos = await _cartao_pedido(
        pedido, "fila" if ocupado else "enviando", posicao=posicao
    )
    try:
        await interaction.edit_original_response(**campos)
    except discord.HTTPException:
        logging.getLogger("bot").exception("Fila: não consegui mostrar o pedido de @%s.", pedido.usuario)
    try:
        pedido.mensagem = await interaction.original_response()
    except discord.HTTPException:
        pedido.mensagem = None
    passo(
        f"Discord: PIN aceito. {pedido.quantidade} para @{pedido.usuario} "
        f"entrou na fila (posição {posicao})."
    )
    _garantir_trabalhador()
    await _fila.put(pedido)


async def enfileirar_painel(usuario: str, exibicao: str, quantidade: int) -> _Pedido:
    """Pedido feito pelo painel: entra na mesma fila dos pedidos do Discord."""
    from registro import passo

    pedido = _Pedido(None, usuario, exibicao, quantidade, origem="painel")
    _esperando.append(pedido)
    passo(
        f"Painel: {quantidade} para @{usuario} entrou na fila (posição {len(_esperando)})."
    )
    _garantir_trabalhador()
    await _fila.put(pedido)
    return pedido


async def enfileirar_loja(
    usuario: str, exibicao: str, quantidade: int, foto: str, ao_comecar, ao_terminar, ao_sair=None,
    codigo: str = "",
) -> _Pedido:
    """Item pago na loja: entra na mesma fila (um envio por vez, com trava e prova pela API)."""
    from registro import passo

    pedido = _Pedido(
        None, usuario, exibicao, quantidade, origem="loja", foto=foto,
        ao_comecar=ao_comecar, ao_terminar=ao_terminar, ao_sair=ao_sair, codigo=codigo,
    )
    _esperando.append(pedido)
    passo(f"Loja: {quantidade} para @{usuario} entrou na fila (posição {len(_esperando)}).")
    _garantir_trabalhador()
    await _fila.put(pedido)
    return pedido


class FormularioOutroNick(discord.ui.Modal, title="Outro nick para receber"):
    nome = discord.ui.Label(
        text="Novo username do Roblox",
        component=discord.ui.TextInput(
            placeholder="Ex.: novo_nick",
            required=True,
            min_length=3,
            max_length=21,
            style=discord.TextStyle.short,
        ),
    )

    def __init__(self, pedido: _Pedido) -> None:
        super().__init__()
        self.pedido = pedido

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _pode_trocar_nick(interaction, self.pedido):
            await interaction.response.send_message(
                "Só o dono ou quem recebeu a DM pode usar este botão.", ephemeral=True
            )
            return
        try:
            pedido = await trocar_nick(self.pedido.id, str(self.nome.component.value or ""))
        except EnvioErro as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.send_message(
            f"{_marca('plus_fila')} @{pedido.usuario} entrou na fila para receber "
            f"{_quantia(pedido.quantidade)} Robux."
        )


class _ViewOutroNick(discord.ui.LayoutView):
    def __init__(self, pedido: _Pedido) -> None:
        super().__init__(timeout=None)
        self.pedido = pedido
        botao = discord.ui.Button(
            label="Informar outro nick",
            style=discord.ButtonStyle.primary,
            emoji=_marca("plus_pessoa"),
        )
        botao.callback = self._abrir
        linha = discord.ui.ActionRow()
        linha.add_item(botao)
        caixa = discord.ui.Container(accent_colour=AMARELO)
        caixa.add_item(discord.ui.TextDisplay(
            f"{_marca('plus_espera')} **Outro nick**\n"
            f"A conta `@{pedido.usuario}` está com o limite diário ou mensal atingido "
            f"e não pode receber **{_quantia(pedido.quantidade)} Robux** agora.\n"
            "-# Nada foi enviado. Informe outro username no botão."
        ))
        caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))
        caixa.add_item(linha)
        self.add_item(caixa)

    async def _abrir(self, interaction: discord.Interaction) -> None:
        if not _pode_trocar_nick(interaction, self.pedido):
            await interaction.response.send_message(
                "Só o dono ou quem recebeu a DM pode usar este botão.", ephemeral=True
            )
            return
        if self.pedido.estado != "aguardando_nick":
            await interaction.response.send_message(
                "Esse pedido já tem outro nick ou não está mais esperando.", ephemeral=True
            )
            return
        await interaction.response.send_modal(FormularioOutroNick(self.pedido))


async def trocar_nick(pedido_id: int, nick: str) -> _Pedido:
    """Recoloca na fila um envio que ficou esperando outro destinatário."""
    from registro import passo

    pedido = next(
        (p for p in (*_atuais, *_esperando, *_historico) if p.id == pedido_id), None
    )
    if pedido is None:
        raise EnvioErro("Pedido não encontrado.")
    if pedido.estado != "aguardando_nick":
        raise EnvioErro("Esse envio não está esperando outro nick.")
    try:
        nick, quantidade = validar(nick, pedido.quantidade)
    except EnvioErro:
        raise
    exibicao, usuario, foto = await asyncio.to_thread(_perfil, nick)
    # Duas respostas quase juntas não podem virar dois envios do mesmo pedido.
    if pedido.estado != "aguardando_nick":
        raise EnvioErro("Esse envio já recebeu outro nick.")
    if pedido in _historico:
        _historico.remove(pedido)
    pedido.usuario, pedido.exibicao, pedido.foto = usuario, exibicao, foto
    pedido.estado = "na fila"
    pedido.resultado = ""
    pedido.erro_codigo = ""
    pedido.terminado = 0.0
    pedido.prints = []
    _esperando.append(pedido)
    _garantir_trabalhador()
    await _fila.put(pedido)
    passo(
        f"Fila: pedido {pedido.id} voltou com @{usuario} para {quantidade} Robux "
        "(outro nick após limite do destinatário)."
    )
    return pedido


async def _avisar_outro_nick(pedido: _Pedido) -> None:
    """Manda na DM da pessoa o botão (ou resposta) para trocar o nick recusado."""
    # Pedido da loja é tratado por loja_discord: o item pago também fica esperando nick.
    if pedido.origem == "loja" or not lista_donos(OWNER_ID):
        return
    try:
        usuario = (
            pedido.interaction.user if pedido.interaction is not None
            else await client.fetch_user(int(lista_donos(OWNER_ID)[0]))
        )
        pedido.dm_id = usuario.id
        if pedido.interaction is not None:
            try:
                await pedido.interaction.followup.send(view=_ViewOutroNick(pedido), ephemeral=False)
                return
            except discord.HTTPException:
                canal = pedido.interaction.channel
                if canal is not None:
                    try:
                        await canal.send(view=_ViewOutroNick(pedido))
                        return
                    except discord.HTTPException:
                        pass
        await usuario.send(view=_ViewOutroNick(pedido))
    except (discord.HTTPException, ValueError):
        logging.getLogger("bot").exception(
            "Fila: não consegui avisar sobre outro nick para @%s.", pedido.usuario
        )


def estado_fila() -> dict:
    return {
        "atual": _atuais[0].resumo() if _atuais else None,
        "atuais": [p.resumo() for p in _atuais],
        "esperando": [p.resumo() for p in _esperando],
        "historico": [p.resumo() for p in reversed(_historico)],
    }


def _garantir_trabalhador() -> None:
    _trabalhadores[:] = [t for t in _trabalhadores if not t.done()]
    while len(_trabalhadores) < _filas_de_envio():
        numero = len(_trabalhadores) + 1
        _trabalhadores.append(asyncio.get_running_loop().create_task(_trabalhar(numero)))


async def _trabalhar(numero: int = 1) -> None:
    while True:
        pedido = await _fila.get()
        try:
            if pedido in _esperando:
                _esperando.remove(pedido)
            _atuais.append(pedido)
            pedido.estado = "enviando"
            if pedido.ao_comecar:
                await pedido.ao_comecar(pedido)
            await _atualizar_posicoes()
            await _processar(pedido)
        except Exception as exc:
            pedido.estado, pedido.resultado = "falhou", str(exc)[:1500]
            logging.getLogger("bot").exception("Fila: erro ao processar @%s.", pedido.usuario)
        finally:
            pedido.terminado = time.time()
            _historico.append(pedido)
            if pedido in _atuais:
                _atuais.remove(pedido)
            _fila.task_done()
            if pedido.ao_terminar:
                try:
                    await pedido.ao_terminar(pedido)
                except Exception:
                    logging.getLogger("bot").exception("Fila: erro no aviso do fim de @%s.", pedido.usuario)


async def _processar(pedido: _Pedido) -> None:
    from registro import falha, passo

    await _mostrar_estado(pedido, "enviando")
    passo(f"Fila: começando {pedido.quantidade} para @{pedido.usuario}.")
    laco = asyncio.get_running_loop()

    def avisar(motivo: str) -> None:
        asyncio.run_coroutine_threadsafe(loja_discord._avisar_dono(
            f"{_marca('plus_espera')} A entrega de **{_quantia(pedido.quantidade)} Robux** para "
            f"`@{pedido.usuario}` está esperando: {motivo}\n-# Ela segue sozinha quando você resolver."
        ), laco)

    try:
        _texto, prints = await laco.run_in_executor(_executor, functools.partial(
            entrega_api.entregar, pedido.codigo or entrega_api.codigo_avulso(), pedido.usuario,
            pedido.quantidade, ao_sair=pedido.ao_sair, avisar=avisar, loja_market=pedido.origem == "loja",
            esperar=entrega_api.ESPERA_RECUPERAVEL if pedido.origem == "loja" else 0,
        ))
    except DestinatarioLimitado as exc:
        # Recusa explícita da Roblox para ESTE nick: não é resultado incerto e nada
        # deve ser repetido para ele. Guarda o pedido esperando outro destinatário.
        pedido.estado = "aguardando_nick"
        pedido.erro_codigo = exc.codigo
        pedido.resultado = str(exc)[:1500]
        pedido.quantidade = exc.quantidade
        pedido.prints = []
        falha(f"Fila: @{pedido.usuario} não pode receber {pedido.quantidade} Robux.")
        await _mostrar_estado(pedido, "aguardando_nick", motivo=pedido.resultado)
        await _avisar_outro_nick(pedido)
        return
    except Exception as exc:
        pedido.estado, pedido.resultado = "falhou", str(exc)[:1500]
        falha(f"Fila: o envio para @{pedido.usuario} falhou.")
        await _mostrar_estado(pedido, "falhou", motivo=str(exc))
        return
    pedido.estado, pedido.resultado, pedido.prints = "concluido", _texto, list(prints)
    passo(f"Fila: envio para @{pedido.usuario} concluído.")
    await _mostrar_estado(pedido, "concluido", prints=list(prints))


def _disponivel() -> tuple[int, int]:
    """Robux que dá para entregar agora e quantas contas do site entram na conta."""
    if not entrega_api.configurado():
        return 0, 0
    contas = [c for c in entrega_api.contas() if entrega_api.pode_enviar(c)]
    return max(0, entrega_api.estoque() - _reserva_da_fila()), len(contas)


def _texto_fila() -> str:
    linhas: list[str] = []
    for atual in _atuais:
        linhas.append(
            f"{_marca('plus_raio')} **Agora:** {_quantia(atual.quantidade)} Robux para `@{atual.usuario}`"
        )
    for posicao, pedido in enumerate(_esperando, start=1):
        linhas.append(
            f"{_marca('plus_fila')} **#{posicao}** · {_quantia(pedido.quantidade)} Robux para `@{pedido.usuario}`"
        )
    return "\n".join(linhas) or f"{_marca('plus_ok')} A fila está vazia."


async def _arquivo_menu(disponivel: int, contas: int) -> discord.File:
    import imagens

    na_fila = len(_esperando) + len(_atuais)
    png = await asyncio.to_thread(imagens.banner_menu, disponivel, contas, 10, na_fila)
    return discord.File(io.BytesIO(png), filename="menu.png")


class FormularioEnvio(discord.ui.Modal, title="Enviar Robux"):
    nome = discord.ui.Label(
        text="Username do Roblox",
        component=discord.ui.TextInput(
            placeholder="Ex.: nick_da_conta",
            required=True,
            min_length=3,
            max_length=21,
            style=discord.TextStyle.short,
        ),
    )
    quantia = discord.ui.Label(
        text="Quantidade de Robux",
        component=discord.ui.TextInput(
            placeholder="Ex.: 100",
            required=True,
            max_length=6,
            style=discord.TextStyle.short,
        ),
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _dono(interaction):
            await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
            return
        bruto = str(self.quantia.component.value or "").strip().replace(".", "")
        if not bruto.isdigit():
            await interaction.response.send_message(
                "A quantidade precisa ser um número.", ephemeral=True
            )
            return
        try:
            nick, quantidade = validar(str(self.nome.component.value or ""), int(bruto))
        except EnvioErro as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.defer()
        try:
            exibicao, usuario, foto = await asyncio.to_thread(_perfil, nick)
        except EnvioErro as exc:
            await interaction.followup.send(str(exc))
            return
        except Exception:
            await interaction.followup.send("Não consegui consultar esse username no Roblox.")
            return
        menu = MenuConfirmacao(exibicao, usuario, quantidade, foto)
        await interaction.followup.send(view=menu, file=await menu.arquivo())


class MenuPrincipal(discord.ui.LayoutView):
    def __init__(self, disponivel: int, contas: int) -> None:
        super().__init__(timeout=None)
        linha = discord.ui.ActionRow()
        enviar = discord.ui.Button(
            label="Enviar Robux",
            style=discord.ButtonStyle.primary,
            emoji=_marca("plus_envio"),
        )
        fila = discord.ui.Button(
            label="Ver fila",
            style=discord.ButtonStyle.secondary,
            emoji=_marca("plus_fila"),
        )
        enviar.callback = self._enviar
        fila.callback = self._fila
        linha.add_item(enviar)
        linha.add_item(fila)
        _tela(
            "confirmar",
            f"{_marca('plus_robux')} **{_quantia(disponivel)} Robux** prontos para enviar em "
            f"**{contas}** conta(s) com Plus\n-# Mínimo de 10 Robux por envio. "
            "Contas abaixo disso ficam de fora.",
            botoes=linha,
            view=self,
            imagem="menu.png",
        )

    async def _fila(self, interaction: discord.Interaction) -> None:
        if not _dono(interaction):
            await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
            return
        await interaction.response.send_message(_texto_fila(), ephemeral=True)

    async def _enviar(self, interaction: discord.Interaction) -> None:
        if not _dono(interaction):
            await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
            return
        await interaction.response.send_modal(FormularioEnvio())


def _intents() -> discord.Intents:
    intents = discord.Intents.default()
    intents.dm_messages = True
    try:
        import atendimento

        if atendimento.quer_ler_servidores():
            intents.message_content = True
            intents.messages = True
    except Exception:
        pass
    return intents


client = commands.Bot(
    command_prefix=(),
    intents=_intents(),
    help_command=None,
)


def _emoji_repetido(exc: BaseException) -> bool:
    texto = str(exc).lower()
    return "already exists" in texto or "já existe" in texto or "ja existe" in texto


async def _carregar_emojis() -> None:
    """Publica os emojis do bot. Se o desenho mudou, apaga o antigo e sobe o novo.

    Um nome repetido no aplicativo não pode derrubar o resto: o painel seguiria
    com o id antigo e o Discord recusa a mensagem (Invalid emoji).
    """
    arquivo_versoes = LOGS / "emojis_versao.json"
    try:
        versoes = json.loads(arquivo_versoes.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        versoes = {}
    log = logging.getLogger("bot")
    try:
        atuais: dict[str, discord.Emoji] = {}
        for emoji in await client.fetch_application_emojis():
            anterior = atuais.get(emoji.name)
            if anterior is not None:
                try:
                    await emoji.delete()
                except discord.HTTPException:
                    pass
                continue
            atuais[emoji.name] = emoji
        desenhos = await asyncio.to_thread(imagens)
    except Exception as exc:
        log.info("Não consegui publicar os emojis do bot (%s). Vou usar os do sistema.", exc)
        EMOJI.update(RESERVA)
        return
    for nome in NOMES:
        png = desenhos[nome]
        versao = assinatura(png)
        emoji = atuais.get(nome)
        try:
            if emoji is not None and versoes.get(nome) == versao:
                EMOJI[nome] = str(emoji)
                continue
            # Tira o id velho antes de apagar, para um erro no meio não deixar o painel apontando para ele.
            EMOJI[nome] = RESERVA[nome]
            if emoji is not None:
                await emoji.delete()
            try:
                novo = await client.create_application_emoji(name=nome, image=png)
            except discord.HTTPException as exc:
                if not _emoji_repetido(exc):
                    raise
                achados = [item for item in await client.fetch_application_emojis() if item.name == nome]
                if not achados:
                    raise
                await achados[0].delete()
                for extra in achados[1:]:
                    try:
                        await extra.delete()
                    except discord.HTTPException:
                        pass
                novo = await client.create_application_emoji(name=nome, image=png)
            EMOJI[nome] = str(novo)
            versoes[nome] = versao
        except Exception as exc:
            log.info("Não consegui publicar o emoji %s (%s). Uso o do sistema.", nome, exc)
            EMOJI[nome] = RESERVA[nome]
    try:
        LOGS.mkdir(exist_ok=True)
        arquivo_versoes.write_text(json.dumps(versoes, indent=2), encoding="utf-8")
    except OSError as exc:
        log.info("Não consegui gravar a versão dos emojis (%s).", exc)


@client.tree.command(name="enviar", description="(Dono) Envia Robux direto, sem pagamento")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.describe(nome="Username do Roblox", quantia="Quantidade de Robux")
async def enviar_comando(
    interaction: discord.Interaction,
    nome: str,
    quantia: app_commands.Range[int, 10, 10000],
) -> None:
    if not _dono(interaction):
        await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
        return
    try:
        validar(nome, int(quantia))
    except EnvioErro as exc:
        await interaction.response.send_message(str(exc))
        return
    await interaction.response.defer(thinking=True)
    try:
        exibicao, usuario, foto = await asyncio.to_thread(_perfil, nome)
    except EnvioErro as exc:
        await interaction.followup.send(str(exc))
        return
    except Exception:
        await interaction.followup.send("Não consegui consultar esse username no Roblox.")
        return
    menu = MenuConfirmacao(exibicao, usuario, int(quantia), foto)
    await interaction.followup.send(view=menu, file=await menu.arquivo())


@client.tree.command(name="fila", description="(Dono) Mostra os envios na fila")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def fila_comando(interaction: discord.Interaction) -> None:
    if not _dono(interaction):
        await interaction.response.send_message("Só você pode usar este bot.", ephemeral=True)
        return
    await interaction.response.send_message(_texto_fila(), ephemeral=True)


class FormularioNovoPin(discord.ui.Modal):
    def __init__(self, tem_pin: bool) -> None:
        super().__init__(title="Trocar PIN" if tem_pin else "Definir PIN")
        self.tem_pin = tem_pin
        self.novo = discord.ui.TextInput(label="Novo PIN (4 a 12 números)", min_length=4, max_length=12)
        self.confirmacao = discord.ui.TextInput(label="Repita o novo PIN", min_length=4, max_length=12)
        self.add_item(self.novo)
        self.add_item(self.confirmacao)
        if tem_pin:
            self.autoriza = discord.ui.TextInput(
                label="Insira o PIN", min_length=4, max_length=12
            )
            self.add_item(self.autoriza)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        import seguranca

        autoriza = str(self.autoriza.value).strip() if self.tem_pin else ""
        try:
            feito = await asyncio.to_thread(
                seguranca.definir_pin, str(self.novo.value), str(self.confirmacao.value),
                pin_atual=autoriza, codigo_2fa=autoriza if len(autoriza) == 6 else "",
            )
        except EnvioErro as exc:
            await interaction.response.send_message(f"{_marca('plus_nao')} {exc}", ephemeral=True)
            return
        await interaction.response.send_message(f"{_marca('plus_pin')} PIN {feito}.", ephemeral=True)


@client.tree.command(name="pin", description="(Dono) Define o PIN ou troca usando o PIN atual ou o autenticador")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def pin_comando(interaction: discord.Interaction) -> None:
    import seguranca

    if not _dono(interaction):
        await interaction.response.send_message("Só o dono pode usar.", ephemeral=True)
        return
    await interaction.response.send_modal(FormularioNovoPin(await asyncio.to_thread(seguranca.tem_pin)))


import loja_discord  # noqa: E402  (precisa do client e das funções acima)

loja_discord.registrar(client, sys.modules[__name__])

if os.environ.get("MODO_CLIENTE", "0").strip() == "1":
    import cliente_gateway  # noqa: E402  configura o gateway pelo Discord na cópia self-host

    cliente_gateway.registrar(client, sys.modules[__name__])

@client.tree.command(name="market", description="(Dono) Completar vendas com o estoque mais barato do Market")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.describe(ativar="Usar fornecedores quando faltar estoque próprio?", teto="Preço máximo por mil em reais, sem taxa de envio. Exemplo 45,50")
async def configurar_market(interaction: discord.Interaction, ativar: bool, teto: str = "") -> None:
    import config_bot
    import re
    if not _dono(interaction):
        await interaction.response.send_message("Somente o dono do bot pode configurar o Market.", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    valor = 0
    if ativar:
        texto = teto.strip().replace(",", ".")
        if not re.fullmatch(r"[0-9]{1,5}(?:[.][0-9]{1,2})?", texto) or not 0 < float(texto) <= 10000:
            await interaction.followup.send("Informe o teto por mil em reais. Exemplo 45,50. A taxa é separada.", ephemeral=True)
            return
        valor = round(float(texto)*100)
        try:
            await asyncio.to_thread(entrega_api.disponibilidade_market, valor)
        except entrega_api.ApiErro as exc:
            await interaction.followup.send("Não alterei o Market. Confira as permissões market:read, market:buy, tasks:write e stock:read no Delivery. " + str(exc)[:170], ephemeral=True)
            return
    config_bot.gravar_env("DELIVERY_MARKET_CENTS", str(valor))
    entrega_api.esquecer()
    import loja
    loja.esquecer_estoque()
    resposta = ("Market ativo. Primeiro usamos seu estoque e compramos só o restante pelo menor preço anunciado, até R$ "
                + f"{valor/100:.2f}".replace(".", ",") + " por mil. Taxas de envio à parte. As compras usam o saldo do Delivery.") if ativar else "Market desligado. Novas vendas usam só o seu estoque."
    await interaction.followup.send(resposta, ephemeral=True)


_comandos_publicados = False


async def _publicar_comandos() -> None:
    global _comandos_publicados
    if _comandos_publicados:
        return
    ultimo: Exception | None = None
    for tentativa in range(3):
        try:
            sincronizados = await client.tree.sync()
        except discord.HTTPException as exc:
            ultimo = exc
            await asyncio.sleep(2 * (tentativa + 1))
            continue
        nomes = ", ".join(f"/{comando.name}" for comando in sincronizados) or "nenhum"
        logging.getLogger("bot").info("Comandos publicados: %s", nomes)
        _comandos_publicados = True
        return
    logging.getLogger("bot").info("Não consegui publicar os comandos: %s", ultimo)


@client.event
async def on_ready() -> None:
    logging.getLogger("bot").info("Bot online como %s.", client.user)
    await _publicar_comandos()
    logging.getLogger("bot").info(
        "Link para os clientes adicionarem o app na conta deles (usam os comandos na DM do bot): "
        "https://discord.com/oauth2/authorize?client_id=%s&integration_type=1&scope=applications.commands",
        client.application_id,
    )
    logging.getLogger("bot").info(
        "Ou ponha o bot num servidor (os comandos funcionam nos canais e na DM): "
        "https://discord.com/oauth2/authorize?client_id=%s&integration_type=0"
        "&scope=bot%%20applications.commands&permissions=0",
        client.application_id,
    )
    await _carregar_emojis()
    await loja_discord.iniciar()
    if os.environ.get("MODO_CLIENTE", "0").strip() != "1":
        import atendimento
        import divulgacao

        await divulgacao.iniciar(client)
        await atendimento.iniciar(client)
    await _subir_painel()


@client.event
async def on_message(message: discord.Message) -> None:
    if os.environ.get("MODO_CLIENTE", "0").strip() != "1":
        import atendimento

        await atendimento.tratar(message)
    await client.process_commands(message)


_painel_ligado = False


async def _subir_painel() -> None:
    """Painel local (http://127.0.0.1:8787) no mesmo processo: mesma fila de envios."""
    global _painel_ligado
    if _painel_ligado or os.environ.get("PAINEL", "1").strip() == "0":
        return
    _painel_ligado = True
    # Rodando como `python bot.py` este módulo é __main__; o painel faz `import bot`
    # e precisa achar ESTE módulo (a mesma fila), não uma cópia nova.
    sys.modules.setdefault("bot", sys.modules[__name__])
    try:
        import painel

        await painel.iniciar(abrir_navegador=os.environ.get("PAINEL_ABRIR", "1") != "0")
    except OSError as exc:
        import errno

        em_uso = getattr(exc, "winerror", None) == 10048 or exc.errno == errno.EADDRINUSE
        if em_uso:
            porta = os.environ.get("PAINEL_PORTA", "8787")
            logging.getLogger("bot").error(
                "O bot já está aberto nesta máquina (o painel já usa a porta %s). Feche a outra "
                "janela do bot antes de abrir de novo. Esta cópia vai fechar para não brigar pela conta.",
                porta,
            )
            raise SystemExit(1) from None
        logging.getLogger("bot").exception("Painel: não consegui abrir.")
    except Exception:
        logging.getLogger("bot").exception("Painel: não consegui abrir.")


_arquivo_de_queda = None  # precisa ficar aberto: é escrito na hora em que o programa cai


def _ligar_registro_de_queda() -> None:
    """Uma queda dentro de uma DLL fecha a janela sem mensagem. Isto deixa o ponto exato
    em logs/queda.log."""
    global _arquivo_de_queda
    import faulthandler
    from datetime import datetime

    try:
        _arquivo_de_queda = open(LOGS / "queda.log", "a", encoding="utf-8")
        _arquivo_de_queda.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S} bot iniciado, processo {os.getpid()}\n")
        _arquivo_de_queda.flush()
        faulthandler.enable(_arquivo_de_queda, all_threads=True)
    except (OSError, RuntimeError, ValueError):
        _arquivo_de_queda = None


def _preparar_log() -> None:
    from registro import ativar, passo

    LOGS.mkdir(exist_ok=True)
    registro = logging.FileHandler(LOGS / "bot.log", encoding="utf-8")
    registro.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
    raiz = logging.getLogger()
    raiz.setLevel(logging.INFO)
    raiz.addHandler(registro)
    if sys.stdout is not None:
        tela = logging.StreamHandler(sys.stdout)
        tela.setFormatter(registro.formatter)
        raiz.addHandler(tela)
    ativar()
    _ligar_registro_de_queda()
    PID.write_text(str(os.getpid()), encoding="utf-8")
    passo(f"Bot iniciado. Processo {os.getpid()}. Registro em logs/envio.log.")

    def _soltar_pid() -> None:
        try:
            if PID.exists() and PID.read_text(encoding="utf-8").strip() == str(os.getpid()):
                PID.unlink()
        except OSError:
            pass

    atexit.register(_soltar_pid)


# True enquanto o painel espera o cliente preencher o token do bot e o ID do dono.
AGUARDANDO_CONFIG = False


def _config_atual() -> tuple[str, str]:
    return (os.environ.get("DISCORD_TOKEN", "").strip(), os.environ.get("DISCORD_OWNER_ID", "").strip())


# Depois de uma queda longa, o discord.py chega a esperar 17 minutos para tentar de novo.
_ESPERA_MAXIMA_REDE = 30


def _limitar_espera_da_reconexao() -> None:
    from discord.backoff import ExponentialBackoff

    original = ExponentialBackoff.delay
    ExponentialBackoff.delay = lambda self: min(original(self), _ESPERA_MAXIMA_REDE)


async def _primeiro_acesso() -> None:
    """Abre o painel antes do Discord. Sem token, espera o cliente preencher em Configurações.

    O painel grava no .env e em os.environ; assim que os dois existem o bot entra
    sozinho, no mesmo processo (mesma fila do painel), sem precisar reiniciar.
    """
    global AGUARDANDO_CONFIG, TOKEN, OWNER_ID
    log = logging.getLogger("bot")
    await _subir_painel()
    TOKEN, OWNER_ID = _config_atual()
    if not TOKEN or not OWNER_ID:
        AGUARDANDO_CONFIG = True
        log.info(
            "Primeiro acesso: no painel (http://127.0.0.1:%s), vá em Configurações e preencha "
            "o Token do bot e o ID do dono. O bot liga sozinho depois de salvar.",
            os.environ.get("PAINEL_PORTA", "8787"),
        )
    recusado = ""
    while True:
        TOKEN, OWNER_ID = _config_atual()
        if not TOKEN or not OWNER_ID or TOKEN == recusado:
            await asyncio.sleep(1)
            continue
        try:
            await client.login(TOKEN)
            break
        except discord.LoginFailure:
            recusado = TOKEN
            AGUARDANDO_CONFIG = True
            log.info("O Discord recusou esse token do bot. Corrija em Configurações no painel.")
        except (OSError, asyncio.TimeoutError, aiohttp.ClientError, discord.DiscordServerError) as exc:
            # Aberto sem internet: espera ela voltar em vez de encerrar.
            log.info("Sem conexão com o Discord (%s). Tento de novo em 10s.", type(exc).__name__)
            await asyncio.sleep(10)
    AGUARDANDO_CONFIG = False
    log.info("Configuração recebida. Ligando o bot.")
    async with client:
        await client.connect()


def main() -> None:
    modo_cliente = os.environ.get("MODO_CLIENTE", "0").strip() == "1"
    if modo_cliente:
        # Cópia self-host (ex.: Discloud/Linux): sem VPN, sem painel local e sem
        # atualizador .exe. A VPN e o painel só fazem sentido na máquina do dono.
        os.environ.setdefault("PAINEL", "0")
    else:
        import atualizador
        import vpn

        vpn.bloquear()  # não abre se a VPN do PC estiver ligada; isso mata o cookie
        atualizador.atualizar_se_preciso()  # antes de tudo: procura uma versão nova e se atualiza
    _preparar_log()
    _limitar_espera_da_reconexao()
    import atendimento
    import divulgacao
    import loja

    loja.reserva_da_fila = _reserva_da_fila

    try:
        entrega_api.soltar_avulsas()
    except EnvioErro as exc:
        logging.getLogger("bot").error("%s", exc)
    divulgacao.desligar_ao_abrir()
    atendimento.desligar_ao_abrir()
    # O painel sobe primeiro. Sem token, o cliente preenche em Configurações e o bot liga
    # no mesmo processo. Não existe passo de criar .env à mão.
    if os.environ.get("PAINEL", "1").strip() == "0" and not (TOKEN and OWNER_ID):
        logging.getLogger("bot").info("Preencha o token do bot e o ID do dono em Configurações no painel.")
        raise SystemExit(1)
    try:
        asyncio.run(_primeiro_acesso())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
