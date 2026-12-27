"""Avaliação depois da compra: DM com 1 a 5 estrelas e um formulário.

Só vale para pedidos da loja (comprados dentro do servidor), uma vez por pedido, quando
ele termina entregue. As respostas vão para o canal escolhido no /painel (ou para a DM dos
donos, se não houver canal) e ficam em dados/feedback.json.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from pathlib import Path

import discord

import loja

log = logging.getLogger("feedback")
ARQUIVO = Path(__file__).resolve().parent / "dados" / "feedback.json"
_trava = threading.RLock()
_cache: dict | None = None

TEXTO_PADRAO = (
    "{cliente}, seu pedido **{pedido}** ({robux} Robux) foi entregue! "
    "Como foi a sua experiência? Toque em uma nota de 1 a 5 estrelas e conte o que achou "
    "da entrega e do servidor."
)
VARIAVEIS = "{cliente} {nome} {pedido} {robux} {contas}"


# ---------------------------------------------------------------- dados


def _ler() -> dict:
    global _cache
    if _cache is None:
        dados: dict = {"ligado": True, "canal_id": 0, "texto": "", "pedidos": {}, "avaliacoes": []}
        try:
            bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
            if isinstance(bruto, dict):
                for chave, valor in bruto.items():
                    if chave in dados and isinstance(valor, type(dados[chave])):
                        dados[chave] = valor
        except (OSError, ValueError):
            pass
        _cache = dados
    return _cache


def _gravar() -> None:
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    temporario = ARQUIVO.with_suffix(".tmp")
    temporario.write_text(json.dumps(_ler(), ensure_ascii=False, indent=2), encoding="utf-8")
    temporario.replace(ARQUIVO)


def ligado() -> bool:
    with _trava:
        return bool(_ler()["ligado"])


def mudar_ligado(valor: bool) -> None:
    with _trava:
        _ler()["ligado"] = bool(valor)
        _gravar()


def canal_id() -> int:
    with _trava:
        return int(_ler()["canal_id"] or 0)


def mudar_canal(valor: int) -> None:
    with _trava:
        _ler()["canal_id"] = int(valor or 0)
        _gravar()


def texto() -> str:
    with _trava:
        return str(_ler()["texto"] or "").strip() or TEXTO_PADRAO


def mudar_texto(valor: str) -> None:
    with _trava:
        _ler()["texto"] = str(valor or "").strip()
        _gravar()


def resumo() -> tuple[int, float]:
    """(quantas avaliações, média de estrelas)."""
    with _trava:
        notas = [int(a.get("estrelas", 0)) for a in _ler()["avaliacoes"]]
    return len(notas), (sum(notas) / len(notas) if notas else 0.0)


def reservar(pedido_id: str, cliente_id: int) -> bool:
    """True na primeira vez que o pedido pede avaliação. Não pergunta duas vezes."""
    with _trava:
        pedidos = _ler()["pedidos"]
        if pedido_id in pedidos:
            return False
        pedidos[pedido_id] = {"cliente_id": int(cliente_id), "quando": time.time(), "respondido": False}
        _gravar()
        return True


def esquecer(pedido_id: str) -> None:
    """A DM não saiu: libera o pedido para tentar de novo."""
    with _trava:
        if _ler()["pedidos"].pop(pedido_id, None) is not None:
            _gravar()


def dono_do_pedido(pedido_id: str) -> tuple[int, bool] | None:
    with _trava:
        item = _ler()["pedidos"].get(pedido_id)
        return (int(item["cliente_id"]), bool(item["respondido"])) if item else None


def registrar(pedido_id: str, estrelas: int, entrega: str, servidor: str) -> dict | None:
    """Guarda a avaliação. None se o pedido não pediu ou já foi respondido."""
    with _trava:
        item = _ler()["pedidos"].get(pedido_id)
        if not item or item["respondido"] or not 1 <= int(estrelas) <= 5:
            return None
        item["respondido"] = True
        avaliacao = {
            "pedido": pedido_id, "cliente_id": item["cliente_id"], "estrelas": int(estrelas),
            "entrega": entrega.strip(), "servidor": servidor.strip(), "quando": time.time(),
        }
        _ler()["avaliacoes"].append(avaliacao)
        _gravar()
        return avaliacao


# ---------------------------------------------------------------- Discord

_PADRAO_ID = r"fb:(?P<pedido>[A-Za-z0-9\-]+):(?P<n>[1-5])"


def _estrela() -> str:
    """O emoji de estrela do bot (segue as cores do tema do /painel). Sem o bot, a estrela comum."""
    try:
        import loja_discord

        return loja_discord.m("loja_estrela")
    except Exception:  # noqa: BLE001
        return "⭐"


def _estrelas(n: int) -> str:
    return _estrela() * int(n)


def _montar(pedido: loja.Pedido) -> str:
    valores = {
        "{cliente}": f"<@{pedido.cliente_id}>",
        "{nome}": pedido.cliente_nome or "cliente",
        "{pedido}": pedido.id,
        "{robux}": f"{pedido.robux_total:,}".replace(",", "."),
        "{contas}": ", ".join(f"@{i.usuario}" for i in pedido.itens) or "—",
    }
    saida = texto()
    for chave, valor in valores.items():
        saida = saida.replace(chave, valor)
    return saida[:3500]


class ModalAvaliacao(discord.ui.Modal, title="Sua avaliação"):
    def __init__(self, pedido_id: str, estrelas: int) -> None:
        super().__init__(title=f"Sua avaliação: {estrelas} de 5 estrelas"[:45])
        self.pedido_id, self.estrelas = pedido_id, estrelas
        self.entrega = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=800, required=False,
            placeholder="Chegou rápido? Veio tudo certo?",
        )
        self.servidor = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, max_length=800, required=False,
            placeholder="O que achou do atendimento e do servidor?",
        )
        self.add_item(discord.ui.Label(text="O que achou da entrega?", component=self.entrega))
        self.add_item(discord.ui.Label(text="O que achou do servidor?", component=self.servidor))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        avaliacao = await _a_thread(registrar, self.pedido_id, self.estrelas,
                                    str(self.entrega.value or ""), str(self.servidor.value or ""))
        if avaliacao is None:
            return await interaction.response.send_message("Esse pedido já foi avaliado. Obrigado!", ephemeral=True)
        await interaction.response.edit_message(view=_tela_obrigado(self.estrelas))
        await _publicar(avaliacao, interaction.user)


async def _a_thread(funcao, *args):
    import asyncio

    return await asyncio.to_thread(funcao, *args)


class BotaoEstrela(discord.ui.DynamicItem[discord.ui.Button], template=_PADRAO_ID):
    """Funciona depois de reiniciar o bot: o pedido e a nota vão no custom_id."""

    def __init__(self, pedido_id: str, n: int) -> None:
        super().__init__(discord.ui.Button(
            label=str(n), emoji=_estrela(), style=discord.ButtonStyle.secondary, custom_id=f"fb:{pedido_id}:{n}",
        ))
        self.pedido_id, self.n = pedido_id, n

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match):
        return cls(match["pedido"], int(match["n"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        dono = dono_do_pedido(self.pedido_id)
        if dono is None or dono[0] != interaction.user.id:
            return await interaction.response.send_message("Essa avaliação não é sua.", ephemeral=True)
        if dono[1]:
            return await interaction.response.send_message("Esse pedido já foi avaliado. Obrigado!", ephemeral=True)
        await interaction.response.send_modal(ModalAvaliacao(self.pedido_id, self.n))


def _tela_pedido(pedido: loja.Pedido) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=0xF59E0B)
    caixa.add_item(discord.ui.TextDisplay(f"## {_estrela()} Avalie sua compra"))
    caixa.add_item(discord.ui.TextDisplay(_montar(pedido)))
    linha = discord.ui.ActionRow()
    for n in range(1, 6):
        linha.add_item(BotaoEstrela(pedido.id, n))
    caixa.add_item(linha)
    view.add_item(caixa)
    return view


def _tela_obrigado(estrelas: int) -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=0x22C55E)
    caixa.add_item(discord.ui.TextDisplay(
        f"## Obrigado pela avaliação!\n{_estrelas(estrelas)} ({estrelas} de 5)\n"
        "Sua opinião ajuda a melhorar a loja."
    ))
    view.add_item(caixa)
    return view


def _tela_previa() -> discord.ui.LayoutView:
    view = discord.ui.LayoutView(timeout=300)
    caixa = discord.ui.Container(accent_colour=0xF59E0B)
    caixa.add_item(discord.ui.TextDisplay(f"## {_estrela()} Avalie sua compra"))
    exemplo = (
        texto().replace("{cliente}", "@cliente").replace("{nome}", "cliente").replace("{pedido}", "SS-EXEMPLO")
        .replace("{robux}", "1.000").replace("{contas}", "@usuario")
    )
    caixa.add_item(discord.ui.TextDisplay(exemplo[:3500]))
    linha = discord.ui.ActionRow()
    for n in range(1, 6):
        linha.add_item(discord.ui.Button(label=str(n), emoji=_estrela(), style=discord.ButtonStyle.secondary, disabled=True))
    caixa.add_item(linha)
    view.add_item(caixa)
    return view


async def pedir(pedido: loja.Pedido, client: discord.Client) -> bool:
    """Manda a DM de avaliação de um pedido da loja que acabou de ser entregue."""
    if not ligado() or client is None or not pedido.cliente_id:
        return False
    if not await _a_thread(reservar, pedido.id, pedido.cliente_id):
        return False
    try:
        usuario = await client.fetch_user(pedido.cliente_id)
        await usuario.send(view=_tela_pedido(pedido))
        return True
    except discord.HTTPException as exc:
        log.info("Feedback: não consegui mandar a DM do pedido %s (%s).", pedido.id, exc)
        await _a_thread(esquecer, pedido.id)  # DM fechada: não conta como pedido avaliado
        return False


async def _publicar(avaliacao: dict, usuario: discord.abc.User) -> None:
    import loja_discord

    n = avaliacao["estrelas"]
    linhas = [
        f"## {_estrelas(n)} Nova avaliação ({n}/5)",
        f"**Cliente:** {usuario.mention} · **Pedido:** `{avaliacao['pedido']}`",
        f"**Entrega:** {avaliacao['entrega'] or '_não escreveu_'}",
        f"**Servidor:** {avaliacao['servidor'] or '_não escreveu_'}",
    ]
    corpo = "\n".join(linhas)[:3900]
    canal = None
    cid = canal_id()
    cliente = loja_discord._client
    if cid and cliente is not None:
        canal = cliente.get_channel(cid)
        if canal is None:
            try:
                canal = await cliente.fetch_channel(cid)
            except discord.HTTPException:
                canal = None
    if canal is not None:
        try:
            view = discord.ui.LayoutView(timeout=None)
            caixa = discord.ui.Container(accent_colour=0xF59E0B)
            caixa.add_item(discord.ui.TextDisplay(corpo))
            view.add_item(caixa)
            await canal.send(view=view, allowed_mentions=discord.AllowedMentions.none())
            return
        except discord.HTTPException as exc:
            log.info("Feedback: não consegui postar no canal %s (%s).", cid, exc)
    await loja_discord._avisar_dono(corpo)
