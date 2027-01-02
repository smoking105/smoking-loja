"""Loja dos clientes no Discord: painel, carrinho por conta, PIX (PushinPay) e entrega.

Fluxo do cliente:
  Painel (/menu ou o painel fixo do /loja) -> Comprar Robux -> carrinho:
    adicionar contas do Roblox (@username + Robux), +/- por conta, remover, esvaziar.
  Se não houver estoque para o carrinho, o botão de pagar fica travado (não vai para o PIX).
  Pagar com PIX -> reserva os Robux e cria a cobrança -> QR Code + copia e cola.
  O bot confere o pagamento (no máximo 1x por minuto por PIX, regra da PushinPay).
  Pago -> cada conta do carrinho entra na fila de envio -> o cliente recebe o aviso.
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import time

import discord
from discord import app_commands

import loja
import entrega_api
import personalizar
import precos
import gateways
from fluxo import ENVIO_MINIMO, EnvioErro, ler_lista_envios, validar

_client: discord.Client | None = None
_bot = None  # o módulo bot (funções _marca, _perfil, enfileirar_loja, OWNER_ID)
_carrinhos: dict[int, list[loja.Item]] = {}
_cupons_carrinho: dict[int, str] = {}
_pagando: set[int] = set()
_selecionado: dict[int, int] = {}
_telas: dict[str, tuple[discord.Interaction, float]] = {}  # pedido -> tela do cliente
_vigia: asyncio.Task | None = None
_iniciado = False
log = logging.getLogger("bot")

ROXO = 0x8B5CF6
CEU = 0x38BDF8
VERDE = 0x22C55E
AMARELO = 0xF59E0B
VERMELHO = 0xEF4444
CINZA = 0x5B5B7A
ESTADOS = {
    "aguardando": ("AGUARDANDO PIX", CEU, "loja_tempo", "Aguardando o pagamento"),
    "pago": ("ENTREGANDO", ROXO, "loja_presente", "Pagamento aprovado! Enviando os Robux"),
    "entregue": ("ENTREGUE", VERDE, "loja_ok", "Pedido entregue"),
    "problema": ("PROBLEMA", VERMELHO, "plus_nao", "Pagamento recebido, mas houve um problema"),
    "expirado": ("EXPIRADO", CINZA, "loja_tempo", "O PIX expirou sem pagamento"),
    "cancelado": ("CANCELADO", CINZA, "loja_lixo", "Pedido cancelado"),
}
ESTADO_ITEM = {
    "pendente": "loja_tempo",
    "na_fila": "plus_fila",
    "enviando": "plus_raio",
    "entregue": "loja_ok",
    "falhou": "plus_nao",
    "aguardando_nick": "plus_espera",
    "carteira": "loja_dinheiro",
    "cancelado": "loja_lixo",
}


def m(nome: str) -> str:
    return _bot._marca(nome)


# estado do pedido -> cor escolhida no /painel
_COR_ESTADO = {
    "aguardando": "aguardando", "pago": "entregando", "entregue": "entregue",
    "problema": "problema", "expirado": "cancelado", "cancelado": "cancelado",
}


def _cor_estado(estado: str) -> int:
    return personalizar.cor(_COR_ESTADO.get(estado, "principal"))


def _q(valor: int) -> str:
    return f"{valor:,}".replace(",", ".")


def _arquivo(png: bytes, nome: str) -> discord.File:
    return discord.File(io.BytesIO(png), filename=nome)


def _minimo() -> int:
    return max(ENVIO_MINIMO, precos.carregar().minimo_robux)


# ---------------------------------------------------------------- painel da loja


_banner = {"png": b"", "quando": 0.0, "chave": None}


def _chave_banner() -> tuple:
    tabela = precos.carregar()
    return precos.k_texto(tabela.k_anuncio), precos.texto_taxa(tabela), tabela.minimo_robux, personalizar.cor("principal")


async def _png_loja(forcar: bool = False) -> bytes:
    """Banner pronto. Só redesenha quando o preço, o mínimo ou a cor principal mudam."""
    chave = await asyncio.to_thread(_chave_banner)
    if _banner["png"] and not forcar and _banner["chave"] == chave:
        return _banner["png"]
    import imagens

    tabela = precos.carregar()
    _banner["png"] = await asyncio.to_thread(
        imagens.banner_loja, precos.k_texto(tabela.k_anuncio),
        precos.texto_taxa(tabela), tabela.minimo_robux,
    )
    _banner["quando"] = time.time()
    _banner["chave"] = chave
    return _banner["png"]




def legenda_menu() -> str:
    """Texto do /menu (editável no /painel). O link do GitHub no fim é fixo."""
    tabela = precos.carregar()
    texto = _painel().montar(
        "menu", minimo=_minimo(), k=f"R$ {precos.k_texto(tabela.k_anuncio)}", taxa=precos.texto_taxa(tabela),
    ).strip()
    return f"{texto}\n-# <{personalizar.LINK_FIXO}>"


def view_inicial_menu() -> discord.ui.LayoutView:
    """Primeira resposta do /menu. Não cita loja.png: o arquivo ainda não foi.

    O Discord recusa a mensagem inteira se o painel aponta para um anexo
    que não está no mesmo pedido (Invalid Form Body).
    """
    if personalizar.menu_imagem() == "padrao":
        return PainelLoja(banner=False)
    return PainelLoja()


def completar_menu(png: bytes) -> tuple[discord.ui.LayoutView, discord.File]:
    """Painel com o banner e o arquivo que precisa ir no mesmo pedido."""
    return PainelLoja(), _arquivo(png, "loja.png")


async def conteudo_menu() -> dict:
    """O que mandar com o /menu: o painel e, se usar o banner do bot, o arquivo dele."""
    if personalizar.menu_imagem() == "padrao":
        png = _banner["png"] or await _png_loja()
        view, arquivo = completar_menu(png)
        return {"view": view, "file": arquivo}
    return {"view": PainelLoja()}


class PainelLoja(discord.ui.LayoutView):
    """Painel fixo da loja. Os botões têm custom_id: continuam funcionando após reiniciar.

    Texto, imagem e botões vêm do /painel. "Pegar o bot grátis" e o link do GitHub são fixos.
    `todos=True` registra todos os botões (inclusive os escondidos) para mensagens antigas.
    """

    def __init__(self, todos: bool = False, *, banner: bool = True) -> None:
        super().__init__(timeout=None)

        def rotulo(chave: str) -> str:
            texto = personalizar.botao_menu(chave)
            return texto or (personalizar.BOTOES_MENU[chave] if todos else "")

        comprar = discord.ui.Button(
            label=rotulo("comprar"), style=discord.ButtonStyle.success,
            emoji=m("loja_carrinho"), custom_id="loja:comprar",
        )
        calcular = discord.ui.Button(
            label=rotulo("calcular") or "-", style=discord.ButtonStyle.secondary,
            emoji=m("loja_calc"), custom_id="loja:calcular",
        )
        pedidos = discord.ui.Button(
            label=rotulo("pedidos") or "-", style=discord.ButtonStyle.secondary,
            emoji=m("loja_sacola"), custom_id="loja:pedidos",
        )
        adquirir = discord.ui.Button(
            label="Pegar o bot grátis", style=discord.ButtonStyle.primary,
            emoji=m("loja_presente"), custom_id="loja:bot",
        )
        comprar.callback = abrir_carrinho
        calcular.callback = _abrir_calculadora
        pedidos.callback = _meus_pedidos
        adquirir.callback = _pegar_bot
        carteira = discord.ui.Button(
            label=rotulo("saldo") or "-", style=discord.ButtonStyle.secondary,
            emoji=m("loja_dinheiro"), custom_id="loja:saldo",
        )
        carteira.callback = _abrir_saldo
        linha = discord.ui.ActionRow()
        visiveis = [comprar]
        for chave, botao in (("calcular", calcular), ("pedidos", pedidos), ("saldo", carteira)):
            if todos or rotulo(chave):
                visiveis.append(botao)
        for botao in (*visiveis, adquirir):
            linha.add_item(botao)
        caixa = discord.ui.Container(accent_colour=personalizar.cor("principal"))
        imagem = personalizar.menu_imagem()
        # banner=False: a primeira resposta do /menu não leva o arquivo. Citar
        # attachment://loja.png sem ele faz o Discord recusar a mensagem.
        if banner and imagem != "nenhuma":
            galeria = discord.ui.MediaGallery()
            galeria.add_item(media="attachment://loja.png" if imagem == "padrao" else imagem)
            caixa.add_item(galeria)
        caixa.add_item(
            discord.ui.TextDisplay(legenda_menu())
        )
        caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))
        caixa.add_item(linha)
        self.add_item(caixa)


# ---------------------------------------------------------------- carrinho


async def _tela_carrinho(uid: int, aviso: str = "") -> tuple[discord.ui.LayoutView, discord.File]:
    import imagens

    itens = _carrinhos.get(uid, [])
    codigo = _cupons_carrinho.get(uid, "")
    cupom = None
    erro_cupom = ""
    if codigo:
        try:
            cupom = await asyncio.to_thread(loja.conferir_cupom, codigo, uid)
        except EnvioErro as exc:
            erro_cupom = str(exc)
    orcamento = loja.orcamento_com_cupom(itens, cupom)
    total, k, _subtotal, taxa, valor, desconto = orcamento
    if cupom and cupom.pontos and itens and not desconto:
        erro_cupom = "O valor do carrinho é baixo demais para esse desconto."
    estoque = await asyncio.to_thread(loja.disponivel)
    motivo = await asyncio.to_thread(loja.validar_carrinho, itens) if itens else None
    png = await asyncio.to_thread(
        imagens.cartao_carrinho,
        [(i.exibicao, i.usuario, i.foto, i.quantidade) for i in itens],
        total, k, precos.reais(valor / 100),
        estoque=estoque, ilimitado=loja.ilimitado(), aviso=motivo or "", taxa=precos.reais(taxa / 100) if taxa and itens else "",
    )
    return TelaCarrinho(uid, itens, motivo, aviso, orcamento, codigo, erro_cupom), _arquivo(png, "carrinho.png")


class TelaCarrinho(discord.ui.LayoutView):
    def __init__(
        self, uid: int, itens: list[loja.Item], motivo: str | None, aviso: str,
        orcamento: tuple[int, str, int, int, int, int], codigo: str, erro_cupom: str,
    ) -> None:
        super().__init__(timeout=3 * 3600)
        self.uid = uid
        self.codigo = codigo
        caixa = discord.ui.Container(accent_colour=personalizar.cor("carrinho"))
        galeria = discord.ui.MediaGallery()
        galeria.add_item(media="attachment://carrinho.png")
        caixa.add_item(galeria)
        total, k, subtotal, taxa, valor, desconto = orcamento
        linhas = []
        if aviso:
            linhas.append(aviso)
        if itens:
            texto_desconto = f"− {precos.reais(desconto / 100)} do cupom `{codigo}` " if desconto else ""
            if codigo and not desconto and not erro_cupom:
                linhas.append(f"-# {m('loja_presente')} Cupom `{codigo}` aplicado.")
            formula = precos.texto_taxa()
            detalhe = f" ({formula})" if precos.carregar().taxa_pix_modo != "fixo" else ""
            linhas.append(
                f"{m('loja_robux')} **{_q(total)} Robux** · K {k} → {precos.reais(subtotal / 100)} "
                f"{texto_desconto}+ {precos.reais(taxa / 100)} taxa PIX{detalhe} = "
                f"{m('loja_dinheiro')} **{precos.reais(valor / 100)}**"
            )
            subtotal -= desconto
            sem_pix = not gateways.configurado()
            if motivo:
                linhas.append(f"{m('plus_nao')} {motivo}")
            if erro_cupom:
                linhas.append(f"{m('plus_nao')} `{codigo}` · {erro_cupom} Troque ou remova o cupom.")
            if sem_pix:
                linhas.append(f"{m('plus_nao')} O PIX ainda não foi configurado pela loja.")
            elif not motivo and not erro_cupom:
                linhas.append(f"-# {m('loja_ok')} Tudo certo. Clique em **Pagar com PIX** para gerar o QR Code.")
            if _usa_saldo():
                tem = _saldo_de(uid)
                robux_carteira = _robux_de(uid)
                if robux_carteira >= total:
                    linhas.append(
                        f"-# {m('loja_robux')} Você tem **{_q(robux_carteira)} Robux** na carteira. "
                        f"Com **Usar Robux da carteira** este pedido sai sem pagar nada."
                    )
                elif robux_carteira > 0:
                    linhas.append(
                        f"-# {m('loja_robux')} Você tem {_q(robux_carteira)} Robux na carteira. "
                        f"Deixe o carrinho com até {_q(robux_carteira)} Robux para usar só a carteira."
                    )
                if tem >= subtotal:
                    linhas.append(
                        f"-# {m('loja_dinheiro')} Seu saldo: **{precos.reais(tem / 100)}**. "
                        f"Com **Pagar com saldo** sai {precos.reais(subtotal / 100)} (sem a taxa do PIX)."
                    )
                elif tem > 0:
                    linhas.append(
                        f"-# {m('loja_dinheiro')} Seu saldo: {precos.reais(tem / 100)}. "
                        f"Faltam {precos.reais((subtotal - tem) / 100)} para pagar com saldo."
                    )
        else:
            linhas.append(
                f"{m('loja_pessoa')} Adicione uma conta do Roblox ou cole uma lista com username e quantidade "
                f"(mínimo {_minimo()} Robux por conta)."
            )
        caixa.add_item(discord.ui.TextDisplay("\n".join(linhas)))
        caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))

        if itens:
            escolhido = min(_selecionado.get(uid, 0), len(itens) - 1)
            _selecionado[uid] = escolhido
            seletor = discord.ui.Select(
                placeholder="Escolha a conta para mudar",
                options=[
                    discord.SelectOption(
                        label=f"@{i.usuario}"[:100],
                        description=f"{_q(i.quantidade)} Robux · {i.exibicao}"[:100],
                        value=str(n),
                        default=n == escolhido,
                        emoji=m("loja_pessoa"),
                    )
                    for n, i in enumerate(itens)
                ],
            )
            seletor.callback = self._selecionar
            linha_sel = discord.ui.ActionRow()
            linha_sel.add_item(seletor)
            caixa.add_item(linha_sel)
            linha_qtd = discord.ui.ActionRow()
            for delta in (-100, -10, 10, 100):
                botao = discord.ui.Button(
                    label=f"{'+' if delta > 0 else '−'}{abs(delta)}",
                    style=discord.ButtonStyle.secondary,
                    emoji=m("loja_mais" if delta > 0 else "loja_menos"),
                )
                botao.callback = self._mudar(delta)
                linha_qtd.add_item(botao)
            remover = discord.ui.Button(label="Remover", style=discord.ButtonStyle.danger, emoji=m("loja_lixo"))
            remover.callback = self._remover
            linha_qtd.add_item(remover)
            caixa.add_item(linha_qtd)

        linha = discord.ui.ActionRow()
        adicionar = discord.ui.Button(label="Adicionar conta", style=discord.ButtonStyle.primary, emoji=m("loja_mais"))
        adicionar.callback = self._adicionar
        linha.add_item(adicionar)
        em_lista = discord.ui.Button(label="Adicionar em lista", style=discord.ButtonStyle.secondary)
        em_lista.callback = self._adicionar_lista
        linha.add_item(em_lista)
        if itens:
            definir = discord.ui.Button(label="Definir quantidade", style=discord.ButtonStyle.secondary, emoji=m("loja_calc"))
            definir.callback = self._definir
            esvaziar = discord.ui.Button(label="Esvaziar", style=discord.ButtonStyle.secondary, emoji=m("loja_lixo"))
            esvaziar.callback = self._esvaziar
            linha.add_item(definir)
            linha.add_item(esvaziar)
        caixa.add_item(linha)
        if itens:
            cupons = discord.ui.ActionRow()
            cupom = discord.ui.Button(label="Trocar cupom" if codigo else "Aplicar cupom")
            cupom.callback = self._aplicar_cupom
            cupons.add_item(cupom)
            if codigo:
                remover_cupom = discord.ui.Button(label="Remover cupom")
                remover_cupom.callback = self._remover_cupom
                cupons.add_item(remover_cupom)
            caixa.add_item(cupons)
        pagar_linha = discord.ui.ActionRow()
        pagar = discord.ui.Button(
            label="Pagar com PIX", style=discord.ButtonStyle.success, emoji=m("loja_pix"),
            disabled=not itens or bool(motivo or erro_cupom) or not gateways.configurado(),
        )
        pagar.callback = self._pagar
        pagar_linha.add_item(pagar)
        if itens and _usa_saldo():
            com_saldo = discord.ui.Button(
                label="Pagar com saldo", style=discord.ButtonStyle.primary, emoji=m("loja_dinheiro"),
                disabled=bool(motivo or erro_cupom) or _saldo_de(uid) < subtotal,
            )
            com_saldo.callback = self._pagar_saldo
            pagar_linha.add_item(com_saldo)
            if _robux_de(uid) > 0:
                com_robux = discord.ui.Button(
                    label="Usar Robux da carteira", style=discord.ButtonStyle.primary, emoji=m("loja_robux"),
                    disabled=bool(motivo) or _robux_de(uid) < total,
                )
                com_robux.callback = self._pagar_robux
                pagar_linha.add_item(com_robux)
        caixa.add_item(pagar_linha)
        self.add_item(caixa)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.uid:
            await interaction.response.send_message("Esse carrinho é de outra pessoa.", ephemeral=True)
            return False
        if self.uid in _pagando:
            await interaction.response.send_message("Já estamos processando seu pedido.", ephemeral=True)
            return False
        return True

    async def _redesenhar(self, interaction: discord.Interaction, aviso: str = "") -> None:
        view, arquivo = await _tela_carrinho(self.uid, aviso)
        await interaction.edit_original_response(view=view, attachments=[arquivo])

    async def _selecionar(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        valor = (interaction.data or {}).get("values", ["0"])[0]
        _selecionado[self.uid] = int(valor)
        await self._redesenhar(interaction)

    def _mudar(self, delta: int):
        async def acao(interaction: discord.Interaction) -> None:
            await interaction.response.defer()
            itens = _carrinhos.get(self.uid, [])
            if not itens:
                return await self._redesenhar(interaction)
            item = itens[_selecionado.get(self.uid, 0)]
            novo = max(_minimo(), min(10000, item.quantidade + delta))
            aviso = ""
            if item.quantidade + delta < _minimo():
                aviso = f"{m('loja_tempo')} O mínimo é {_minimo()} Robux por conta. Use **Remover** para tirar a conta."
            item.quantidade = novo
            await self._redesenhar(interaction, aviso)

        return acao

    async def _remover(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        itens = _carrinhos.get(self.uid, [])
        if itens:
            removido = itens.pop(_selecionado.get(self.uid, 0))
            if not itens:
                _cupons_carrinho.pop(self.uid, None)
            _selecionado[self.uid] = 0
            await self._redesenhar(interaction, f"{m('loja_lixo')} @{removido.usuario} saiu do carrinho.")
        else:
            await self._redesenhar(interaction)

    async def _esvaziar(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        _carrinhos.pop(self.uid, None)
        _cupons_carrinho.pop(self.uid, None)
        await self._redesenhar(interaction, f"{m('loja_lixo')} Carrinho esvaziado.")

    async def _adicionar(self, interaction: discord.Interaction) -> None:
        if len(_carrinhos.get(self.uid, [])) >= loja.MAXIMO_ITENS:
            await interaction.response.send_message(
                f"No máximo {loja.MAXIMO_ITENS} contas por pedido.", ephemeral=True
            )
            return
        await interaction.response.send_modal(ModalConta(self))

    async def _adicionar_lista(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalListaContas(self))

    async def _definir(self, interaction: discord.Interaction) -> None:
        itens = _carrinhos.get(self.uid, [])
        if not itens:
            return await interaction.response.defer()
        await interaction.response.send_modal(ModalQuantidade(self, itens[_selecionado.get(self.uid, 0)]))

    async def _pagar_saldo(self, interaction: discord.Interaction) -> None:
        await self._pagar_com(interaction, loja.criar_pedido_com_saldo)

    async def _aplicar_cupom(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalCupom(self))

    async def _remover_cupom(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        _cupons_carrinho.pop(self.uid, None)
        await self._redesenhar(interaction, "Cupom removido.")

    async def _pagar_robux(self, interaction: discord.Interaction) -> None:
        await self._pagar_com(interaction, loja.criar_pedido_com_robux)

    async def _pagar_com(self, interaction: discord.Interaction, criar) -> None:
        await interaction.response.defer()
        try:
            pedido = await self._criar_pedido(interaction, criar)
        except EnvioErro as exc:
            return await self._redesenhar(interaction, f"{m('plus_nao')} {exc}")
        except Exception:
            log.exception("Loja: erro ao pagar com saldo.")
            return await self._redesenhar(interaction, f"{m('plus_nao')} Não consegui pagar com o saldo agora. Tente de novo.")
        _telas[pedido.id] = (interaction, time.time())
        _marcar_topico(pedido, interaction)
        view, arquivos = await _tela_pedido(pedido)
        await interaction.edit_original_response(view=view, attachments=arquivos)
        await _pagamento_confirmado(pedido)

    async def _pagar(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        try:
            pedido = await self._criar_pedido(interaction, loja.criar_pedido)
        except EnvioErro as exc:
            return await self._redesenhar(interaction, f"{m('plus_nao')} {exc}")
        except Exception:
            log.exception("Loja: erro ao criar o PIX.")
            return await self._redesenhar(interaction, f"{m('plus_nao')} Não consegui gerar o PIX agora. Tente de novo.")
        _telas[pedido.id] = (interaction, time.time())
        _marcar_topico(pedido, interaction)
        _adiantar_entrega(pedido)
        view, arquivo = await _tela_pix(pedido)
        await interaction.edit_original_response(view=view, attachments=[arquivo])
        onde = f" · atendimento em <#{pedido.topico_id}>" if pedido.topico_id else ""
        await _avisar_dono(
            f"{m('loja_tempo')} Novo pedido **{pedido.id}** de {interaction.user.mention}: "
            f"{_q(pedido.robux_total)} Robux · {precos.reais(pedido.valor_centavos / 100)} (aguardando PIX){onde}"
        )

    async def _criar_pedido(self, interaction: discord.Interaction, criar) -> loja.Pedido:
        if self.uid in _pagando:
            raise EnvioErro("Já estamos processando seu pedido.")
        codigo = _cupons_carrinho.get(self.uid, "")
        if criar is not loja.criar_pedido_com_robux and codigo != self.codigo:
            raise EnvioErro("O cupom mudou. Confira o valor atualizado antes de pagar.")
        _pagando.add(self.uid)
        try:
            itens = [
                loja.Item(i.usuario, i.exibicao, i.foto, i.quantidade)
                for i in _carrinhos.get(self.uid, [])
            ]
            foto = str(interaction.user.display_avatar.replace(format="png", size=256).url)
            nome = interaction.user.global_name or interaction.user.display_name or str(interaction.user)
            opcoes = {} if criar is loja.criar_pedido_com_robux else {"cupom": codigo}
            pedido = await asyncio.to_thread(criar, self.uid, nome, itens, foto, **opcoes)
            _carrinhos.pop(self.uid, None)
            _cupons_carrinho.pop(self.uid, None)
            return pedido
        finally:
            _pagando.discard(self.uid)


class ModalCupom(discord.ui.Modal, title="Aplicar cupom"):
    codigo = discord.ui.TextInput(label="Código do cupom", min_length=2, max_length=32)

    def __init__(self, tela: TelaCarrinho) -> None:
        super().__init__()
        self.tela = tela

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.tela.interaction_check(interaction):
            return
        await interaction.response.defer()
        try:
            cupom = await asyncio.to_thread(loja.conferir_cupom, self.codigo.value, self.tela.uid)
        except EnvioErro as exc:
            return await self.tela._redesenhar(interaction, str(exc))
        if not _carrinhos.get(self.tela.uid) or self.tela.uid in _pagando:
            return await interaction.followup.send("Abra o carrinho para aplicar o cupom.", ephemeral=True)
        _cupons_carrinho[self.tela.uid] = cupom.codigo
        await self.tela._redesenhar(interaction, f"Cupom `{cupom.codigo}` aplicado" + (f" ({cupom.percentual})." if cupom.pontos else "."))


class ModalListaContas(discord.ui.Modal, title="Adicionar contas em lista"):
    lista = discord.ui.Label(
        text="Username e quantidade por linha",
        description=f"O carrinho aceita até {loja.MAXIMO_ITENS} contas. Usernames repetidos somam os Robux.",
        component=discord.ui.TextInput(
            style=discord.TextStyle.paragraph, placeholder="nick1 500\nnick2 1000", max_length=500,
        ),
    )

    def __init__(self, tela: TelaCarrinho) -> None:
        super().__init__()
        self.tela = tela

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not await self.tela.interaction_check(interaction):
            return
        try:
            envios = ler_lista_envios(str(self.lista.component.value), loja.MAXIMO_ITENS, _minimo())
        except EnvioErro as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.defer()
        perfis = {}
        for linha, nick, _ in envios:
            if nick.casefold() in perfis:
                continue
            try:
                perfis[nick.casefold()] = await asyncio.to_thread(_bot._perfil, nick)
            except EnvioErro as exc:
                return await interaction.followup.send(f"Linha {linha} (@{nick}): {exc}", ephemeral=True)
            except Exception:
                log.exception("Loja: erro ao consultar perfil da lista.")
                return await interaction.followup.send(f"Linha {linha}: não consegui consultar @{nick}.", ephemeral=True)
        uid = self.tela.uid
        if uid in _pagando:
            return await interaction.followup.send("Já estamos processando seu pedido.", ephemeral=True)
        itens = {item.usuario.casefold(): item for item in _carrinhos.get(uid, [])}
        novos = {}
        for linha, nick, quantidade in envios:
            exibicao, nome, foto = perfis[nick.casefold()]
            chave = nome.casefold()
            anterior = novos.get(chave) or itens.get(chave)
            total = quantidade + (anterior.quantidade if anterior else 0)
            if total > 10000:
                return await interaction.followup.send(
                    f"Linha {linha}: @{nome} passaria de 10.000 Robux no carrinho.", ephemeral=True,
                )
            novos[chave] = loja.Item(nome, exibicao.replace("\\", ""), foto, total)
        atualizados = {**itens, **novos}
        if len(atualizados) > loja.MAXIMO_ITENS:
            return await interaction.followup.send(
                f"O carrinho aceita até {loja.MAXIMO_ITENS} contas. Retire algumas ou envie uma lista menor.",
                ephemeral=True,
            )
        _carrinhos[uid] = list(atualizados.values())
        _selecionado[uid] = list(atualizados).index(chave)
        await self.tela._redesenhar(interaction, f"Lista aplicada. Contas adicionadas ou atualizadas: **{len(novos)}**.")


class ModalConta(discord.ui.Modal, title="Adicionar conta do Roblox"):
    usuario = discord.ui.Label(
        text="Username do Roblox",
        description="O @ da pessoa, não o nome de exibição",
        component=discord.ui.TextInput(placeholder="ex.: seu_nick", min_length=3, max_length=21),
    )
    quantidade = discord.ui.Label(
        text="Quantos Robux",
        component=discord.ui.TextInput(placeholder="ex.: 500", max_length=6),
    )

    def __init__(self, tela: TelaCarrinho) -> None:
        super().__init__()
        self.tela = tela

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bruto = str(self.quantidade.component.value or "").strip().replace(".", "")
        try:
            nick, qtd = validar(str(self.usuario.component.value or ""), int(bruto) if bruto.isdigit() else 0)
        except EnvioErro as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        if qtd < _minimo():
            return await interaction.response.send_message(f"O mínimo é {_minimo()} Robux por conta.", ephemeral=True)
        await interaction.response.defer()
        try:
            exibicao, nome, foto = await asyncio.to_thread(_bot._perfil, nick)
        except EnvioErro as exc:
            return await self.tela._redesenhar(interaction, f"{m('plus_nao')} {exc}")
        except Exception:
            return await self.tela._redesenhar(interaction, f"{m('plus_nao')} Não consegui consultar esse username agora.")
        itens = _carrinhos.setdefault(self.tela.uid, [])
        existente = next((i for i in itens if i.usuario.casefold() == nome.casefold()), None)
        if existente:
            existente.quantidade = min(10000, existente.quantidade + qtd)
            _selecionado[self.tela.uid] = itens.index(existente)
            aviso = f"{m('loja_mais')} +{_q(qtd)} Robux para @{nome}."
        else:
            itens.append(loja.Item(nome, exibicao.replace("\\", ""), foto, qtd))
            _selecionado[self.tela.uid] = len(itens) - 1
            aviso = f"{m('loja_mais')} @{nome} entrou no carrinho com {_q(qtd)} Robux."
        await self.tela._redesenhar(interaction, aviso)


class ModalQuantidade(discord.ui.Modal, title="Definir quantidade"):
    quantidade = discord.ui.Label(
        text="Robux para esta conta",
        component=discord.ui.TextInput(placeholder="ex.: 1000", max_length=6),
    )

    def __init__(self, tela: TelaCarrinho, item: loja.Item) -> None:
        super().__init__(title=f"Robux para @{item.usuario}"[:45])
        self.tela, self.item = tela, item

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bruto = str(self.quantidade.component.value or "").strip().replace(".", "")
        if not bruto.isdigit() or not (_minimo() <= int(bruto) <= 10000):
            return await interaction.response.send_message(
                f"Digite um número entre {_minimo()} e 10.000.", ephemeral=True
            )
        await interaction.response.defer()
        self.item.quantidade = int(bruto)
        await self.tela._redesenhar(interaction, f"{m('loja_calc')} @{self.item.usuario} agora com {_q(int(bruto))} Robux.")


# ---------------------------------------------------------------- tópico da compra

_topicos: dict[tuple[int, int], int] = {}      # (canal, cliente) -> tópico aberto
_dono_do_topico: dict[int, int] = {}           # tópico -> cliente
_msg_topico: dict[str, discord.Message] = {}   # pedido -> mensagem principal no tópico
_aviso_topico: dict[int, float] = {}


async def _avisar_sem_topico(canal, motivo: str) -> None:
    if time.time() - _aviso_topico.get(canal.id, 0) < 3600:
        return
    _aviso_topico[canal.id] = time.time()
    await _avisar_dono(
        f"{m('plus_nao')} Não consegui abrir o tópico da compra em {canal.mention}: {motivo} "
        "A compra seguiu no privado (só a pessoa vê). Dê ao bot **Criar tópicos privados**, "
        "**Enviar mensagens em tópicos** e **Gerenciar tópicos** nesse canal."
    )


async def _canal_topico(topico_id: int):
    if not topico_id or _client is None:
        return None
    canal = _client.get_channel(topico_id)
    if canal is None:
        try:
            canal = await _client.fetch_channel(topico_id)
        except discord.HTTPException:
            return None
    return canal if isinstance(canal, discord.Thread) else None


async def _topico_da_compra(interaction: discord.Interaction) -> discord.Thread | None:
    """Tópico privado no canal do /menu para atender a compra. None = segue no privado."""
    if not personalizar.topico_ligado() or interaction.guild is None:
        return None
    canal = interaction.channel
    usuario = interaction.user
    if isinstance(canal, discord.Thread):
        dono_topico = _dono_do_topico.get(canal.id)
        privado = canal.type == discord.ChannelType.private_thread
        if not canal.locked and (dono_topico == usuario.id or (dono_topico is None and privado)):
            _dono_do_topico[canal.id] = usuario.id  # depois de reiniciar o bot, o mapa está vazio
            return canal  # já está no tópico dele
        canal = canal.parent
    if not isinstance(canal, discord.TextChannel):
        return None
    existente = _topicos.get((canal.id, usuario.id))
    if existente:
        topico = await _canal_topico(existente)
        if topico is not None and not topico.locked:
            if topico.archived:
                try:
                    await topico.edit(archived=False)
                except discord.HTTPException:
                    topico = None
            if topico is not None:
                return topico
    eu = interaction.guild.me
    permissoes = canal.permissions_for(eu) if eu else None
    if permissoes is None or not (permissoes.create_private_threads and permissoes.send_messages_in_threads):
        await _avisar_sem_topico(canal, "o bot não tem permissão para criar tópicos privados.")
        return None
    nome = usuario.global_name or usuario.display_name or usuario.name
    try:
        topico = await canal.create_thread(
            name=f"🛒 {nome}"[:100],
            type=discord.ChannelType.private_thread,
            invitable=False,
            auto_archive_duration=1440,
            reason=f"Compra de {usuario}",
        )
        await topico.add_user(usuario)
    except discord.HTTPException as exc:
        await _avisar_sem_topico(canal, f"o Discord recusou ({exc.status}).")
        return None
    for dono in _donos():
        if int(dono) == usuario.id:
            continue
        try:
            await topico.add_user(discord.Object(id=int(dono)))
        except discord.HTTPException:
            pass  # o dono não está nesse servidor
    _topicos[(canal.id, usuario.id)] = topico.id
    _dono_do_topico[topico.id] = usuario.id
    try:
        await topico.send(_painel().montar("topico", usuario.id))
    except discord.HTTPException:
        pass
    return topico


def _marcar_topico(pedido: loja.Pedido, interaction: discord.Interaction) -> None:
    """Pedido feito dentro do tópico: o andamento e a entrega vão para lá."""
    canal = interaction.channel
    if isinstance(canal, discord.Thread) and _dono_do_topico.get(canal.id, pedido.cliente_id) == pedido.cliente_id:
        pedido.topico_id = canal.id
        loja.salvar_pedido(pedido)
        if interaction.message is not None:
            _msg_topico[pedido.id] = interaction.message


async def _no_topico(pedido: loja.Pedido, nova: bool) -> bool:
    """Mostra o andamento no tópico. `nova` manda uma mensagem nova (avisa a pessoa);
    senão atualiza a principal. False se o tópico não existe mais."""
    topico = await _canal_topico(pedido.topico_id)
    if topico is None:
        return False
    if topico.archived or topico.locked:
        if pedido.estado in ("expirado", "cancelado"):
            return True  # já foi avisado antes de fechar
        try:
            await topico.edit(archived=False, locked=False)  # ex.: PIX pago depois de vencer
        except discord.HTTPException:
            return False
    try:
        mensagem = _msg_topico.get(pedido.id)
        if mensagem is not None:
            view, arquivos = await _tela_pedido(pedido)
            try:
                await mensagem.edit(view=view, attachments=arquivos)
            except discord.HTTPException:
                mensagem = None
        if nova or mensagem is None:
            view, arquivos = await _tela_pedido(pedido)
            await topico.send(f"<@{pedido.cliente_id}>", allowed_mentions=discord.AllowedMentions(users=True))
            _msg_topico[pedido.id] = await topico.send(view=view, files=arquivos)
        return True
    except discord.HTTPException as exc:
        log.info("Loja: não consegui atualizar o tópico do pedido %s: %s", pedido.id, exc)
        return False


FECHAR_TOPICO = 60  # segundos entre o aviso de fim e o tópico fechar
INATIVIDADE_TOPICO = 24 * 3600  # sem mensagem nova, o tópico é apagado
_LIMPEZA_TOPICO = 10 * 60
_limpeza_topico = {"quando": 0.0}


async def _fechar_topico(pedido: loja.Pedido, depois: float = FECHAR_TOPICO) -> None:
    """Compra finalizada (entregue, cancelada ou vencida): avisa, espera e fecha o tópico.
    Fechado = trancado e arquivado; o histórico continua lá e só a loja reabre."""
    topico = await _canal_topico(pedido.topico_id)
    if topico is None or topico.locked:
        return
    chave = "topico_fim" if pedido.estado == "entregue" else "topico_cancelado"
    try:
        await topico.send(_painel().montar(chave, pedido.cliente_id, pedido))
    except discord.HTTPException:
        return

    async def depois_fecha() -> None:
        await asyncio.sleep(depois)
        abertos = [
            p for p in loja.do_cliente(pedido.cliente_id, 20)
            if p.topico_id == topico.id and p.estado in ("aguardando", "pago")
        ]
        if abertos:
            return  # a pessoa fez outro pedido no mesmo tópico
        nome = topico.name.lstrip("🛒✅❌ ")
        marca = "✅" if pedido.estado == "entregue" else "❌"
        try:
            await topico.edit(name=f"{marca} {nome}"[:100], locked=True, archived=True)
        except discord.HTTPException:
            try:
                await topico.edit(archived=True)  # sem "Gerenciar tópicos": só arquiva
            except discord.HTTPException as exc:
                log.info("Loja: não consegui fechar o tópico do pedido %s: %s", pedido.id, exc)
                return
        for chave_topico, valor in list(_topicos.items()):
            if valor == topico.id:
                _topicos.pop(chave_topico, None)

    asyncio.get_running_loop().create_task(depois_fecha())


def _e_topico_da_loja(topico, conhecidos: set[int]) -> bool:
    """Só os tópicos privados que a loja abriu. Um tópico qualquer do servidor fica."""
    tipo = getattr(topico, "type", None)
    if tipo not in (None, discord.ChannelType.private_thread):
        return False
    if getattr(topico, "id", 0) in conhecidos:
        return True
    return (getattr(topico, "name", "") or "").startswith(("🛒", "✅", "❌"))


def _atividade_topico(topico) -> float:
    """Quando foi a última mensagem. Sem isso, usa o arquivo ou a criação."""
    ultimo = getattr(topico, "last_message_id", None)
    if ultimo:
        return discord.utils.snowflake_time(ultimo).timestamp()
    arquivo = getattr(topico, "archive_timestamp", None)
    if arquivo is not None:
        return arquivo.timestamp()
    criado = getattr(topico, "created_at", None)
    if criado is not None:
        return criado.timestamp()
    return time.time()


def deve_excluir_topico(topico, agora: float, abertos: set[int], conhecidos: set[int]) -> bool:
    """True se o tópico está parado há 24h e não tem PIX nem entrega em andamento."""
    if not _e_topico_da_loja(topico, conhecidos):
        return False
    if getattr(topico, "id", 0) in abertos:
        return False
    return agora - _atividade_topico(topico) >= INATIVIDADE_TOPICO


def _ids_dos_topicos() -> tuple[set[int], set[int]]:
    """(tópicos que a loja conhece, tópicos com pedido ainda aberto)."""
    conhecidos = set(_topicos.values())
    abertos: set[int] = set()
    for pedido in loja.recentes(500):
        if not pedido.topico_id:
            continue
        conhecidos.add(pedido.topico_id)
        if pedido.estado in ("aguardando", "pago"):
            abertos.add(pedido.topico_id)
    return conhecidos, abertos


def _esquecer_topico(topico_id: int) -> None:
    _dono_do_topico.pop(topico_id, None)
    for chave, valor in list(_topicos.items()):
        if valor == topico_id:
            _topicos.pop(chave, None)


async def _listar_topicos_da_loja(conhecidos: set[int]) -> list:
    """Tópicos abertos e os privados arquivados que o bot ainda participa."""
    if _client is None:
        return []
    vistos = {}
    for topico_id in conhecidos:
        topico = await _canal_topico(topico_id)
        if topico is not None:
            vistos[topico.id] = topico
    for guild in list(getattr(_client, "guilds", []) or []):
        try:
            ativos = await guild.active_threads()
        except discord.HTTPException:
            ativos = []
        for topico in ativos:
            if _e_topico_da_loja(topico, conhecidos):
                vistos[topico.id] = topico
        for canal in getattr(guild, "text_channels", []):
            try:
                async for topico in canal.archived_threads(private=True, joined=True, limit=50):
                    if _e_topico_da_loja(topico, conhecidos):
                        vistos[topico.id] = topico
            except discord.HTTPException:
                continue
    return list(vistos.values())


async def _limpar_topicos_inativos() -> None:
    """Apaga o tópico da pessoa depois de um dia sem mensagem nova."""
    conhecidos, abertos = await asyncio.to_thread(_ids_dos_topicos)
    agora = time.time()
    for topico in await _listar_topicos_da_loja(conhecidos):
        if not deve_excluir_topico(topico, agora, abertos, conhecidos):
            continue
        try:
            await topico.delete(reason="Tópico da compra inativo")
        except discord.HTTPException as exc:
            log.info("Loja: não consegui apagar o tópico %s: %s", getattr(topico, "id", "?"), exc)
            continue
        _esquecer_topico(topico.id)
        log.info("Loja: tópico %s apagado por inatividade.", topico.id)


async def abrir_carrinho(interaction: discord.Interaction) -> None:
    await interaction.response.defer(ephemeral=True, thinking=True)
    topico = await _topico_da_compra(interaction)
    if topico is not None:
        try:
            view, arquivo = await _tela_carrinho(interaction.user.id)
            await topico.send(view=view, file=arquivo)
            await interaction.followup.send(
                f"{m('loja_carrinho')} Seu atendimento está em {topico.mention}.", ephemeral=True
            )
            return
        except discord.HTTPException as exc:
            log.info("Loja: não consegui abrir o carrinho no tópico: %s", exc)
    view, arquivo = await _tela_carrinho(interaction.user.id)
    await interaction.followup.send(view=view, file=arquivo, ephemeral=True)


# ---------------------------------------------------------------- PIX e acompanhamento


def _adiantar_entrega(pedido: loja.Pedido) -> None:
    """O Roblox da conta que vai enviar já abre enquanto o cliente paga."""
    if pedido.itens:
        asyncio.get_running_loop().run_in_executor(None, entrega_api.adiantar, pedido.itens[0].falta)


def _texto_cupom(pedido: loja.Pedido) -> str:
    desconto = f" · desconto de {precos.reais(pedido.desconto_centavos / 100)}" if pedido.desconto_centavos else ""
    return f"Cupom `{pedido.cupom}`{desconto}"


async def _tela_pix(pedido: loja.Pedido) -> tuple[discord.ui.LayoutView, discord.File]:
    import imagens

    minutos = max(1, int((pedido.expira - time.time()) // 60))
    png = await asyncio.to_thread(
        imagens.cartao_pix, pedido.qr_png, precos.reais(pedido.valor_centavos / 100),
        pedido.robux_total, pedido.id, minutos,
    )
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=personalizar.cor("aguardando"))
    galeria = discord.ui.MediaGallery()
    galeria.add_item(media="attachment://pix.png")
    caixa.add_item(galeria)
    contas = ", ".join(f"`@{i.usuario}` ({_q(i.quantidade)})" for i in pedido.itens)
    desconto = (
        f"-# {_texto_cupom(pedido)}\n" if pedido.cupom else ""
    )
    caixa.add_item(
        discord.ui.TextDisplay(
            f"{m('loja_pix')} **PIX copia e cola**\n```{pedido.copia_e_cola}```\n"
            f"{m('loja_pessoa')} Para: {contas}\n{desconto}"
            f"-# {m('loja_tempo')} Vale até <t:{int(pedido.expira)}:t> (<t:{int(pedido.expira)}:R>). "
            "Assim que o pagamento cair, os Robux saem sozinhos e você recebe o aviso."
        )
    )
    caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))
    linha = discord.ui.ActionRow()
    pago = discord.ui.Button(label="Já paguei", style=discord.ButtonStyle.success, emoji=m("loja_ok"))
    copiar = discord.ui.Button(label="Só o código", style=discord.ButtonStyle.secondary, emoji=m("loja_pix"))
    cancelar = discord.ui.Button(label="Cancelar pedido", style=discord.ButtonStyle.danger, emoji=m("loja_lixo"))
    pago.callback = _botao_ja_paguei(pedido.id)
    copiar.callback = _botao_copiar(pedido.id)
    cancelar.callback = _botao_cancelar(pedido.id)
    for botao in (pago, copiar, cancelar):
        linha.add_item(botao)
    caixa.add_item(linha)
    view.add_item(caixa)
    return view, _arquivo(png, "pix.png")


def _caminhos_comprovante(pedido: loja.Pedido) -> list:
    """Prints da transferência que ainda existem em logs/, no máximo 8 por mensagem."""
    vistos: list[str] = []
    saida = []
    for item in pedido.itens:
        for nome in item.comprovantes:
            if nome in vistos or loja._nome_comprovante(nome) != nome:
                continue
            caminho = entrega_api.PASTA_LOGS / nome
            if caminho.is_file():
                vistos.append(nome)
                saida.append(caminho)
    return saida[:8]


async def _tela_pedido(pedido: loja.Pedido) -> tuple[discord.ui.LayoutView, list[discord.File]]:
    import imagens

    rotulo, _cor, emoji, titulo = ESTADOS[pedido.estado]
    cor = _cor_estado(pedido.estado)
    png = await asyncio.to_thread(
        imagens.cartao_carrinho,
        [(i.exibicao, i.usuario, i.foto, i.quantidade) for i in pedido.itens],
        pedido.robux_total, pedido.k, precos.reais(pedido.valor_centavos / 100),
        estoque=0, estado=rotulo,
    )
    linhas = [f"{m(emoji)} **{titulo}** · pedido `{pedido.id}`"]
    for item in pedido.itens:
        texto = {
            "pendente": "aguardando",
            "na_fila": "na fila de envio",
            "enviando": "enviando agora",
            "entregue": "entregue",
            "falhou": "não enviado",
            "aguardando_nick": "esperando a loja",
            "carteira": f"não pôde receber · {_q(item.falta)} Robux foram para a sua carteira",
            "cancelado": "cancelado, estoque devolvido",
        }[item.estado]
        linhas.append(f"{m(ESTADO_ITEM[item.estado])} `@{item.usuario}` · {_q(item.quantidade)} Robux · {texto}")
    if pedido.cupom:
        linhas.append(f"-# {_texto_cupom(pedido)}")
    provas = _caminhos_comprovante(pedido)
    na_carteira = _na_carteira(pedido)
    if na_carteira:
        linhas.append(_texto_carteira(pedido))
    elif pedido.estado == "entregue":
        linhas.append(_painel().montar("entregue_tela", pedido.cliente_id, pedido))
    elif pedido.estado == "problema":
        linhas.append("-# Seu pagamento está seguro. A equipe já foi avisada e vai resolver com você.")
    elif pedido.estado in ("expirado", "cancelado"):
        linhas.append("-# Não pague este PIX. Se já pagou, fique tranquilo: o bot confere e entrega.")
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=cor)
    galeria = discord.ui.MediaGallery()
    galeria.add_item(media="attachment://pedido.png")
    caixa.add_item(galeria)
    if pedido.estado == "pago":
        linhas.append("-# Clique em **Atualizar** para ver o andamento da entrega.")
    caixa.add_item(discord.ui.TextDisplay("\n".join(linhas)))
    if pedido.estado not in ("entregue", "cancelado"):
        linha = discord.ui.ActionRow()
        atualizar = discord.ui.Button(label="Atualizar", style=discord.ButtonStyle.secondary, emoji=m("loja_tempo"))
        atualizar.callback = _botao_atualizar(pedido.id)
        linha.add_item(atualizar)
        caixa.add_item(linha)
    elif na_carteira and _usa_saldo():
        linha = discord.ui.ActionRow()
        carteira = discord.ui.Button(label="Abrir carteira", style=discord.ButtonStyle.primary, emoji=m("loja_dinheiro"))
        carteira.callback = _abrir_saldo
        comprar = discord.ui.Button(label="Usar em outro nick", style=discord.ButtonStyle.success, emoji=m("loja_carrinho"))
        comprar.callback = abrir_carrinho
        linha.add_item(carteira)
        linha.add_item(comprar)
        caixa.add_item(linha)
    if provas:
        caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))
        caixa.add_item(discord.ui.TextDisplay(
            f"{m('loja_ok')} **Comprovante** da transferência no Roblox."
        ))
        galeria_prova = discord.ui.MediaGallery()
        for caminho in provas:
            galeria_prova.add_item(media=f"attachment://{caminho.name}")
        caixa.add_item(galeria_prova)
    elif pedido.estado == "entregue":
        caixa.add_item(discord.ui.TextDisplay(
            "-# Este pedido foi entregue antes de o comprovante ficar salvo."
        ))
    view.add_item(caixa)
    arquivos = [_arquivo(png, "pedido.png")]
    arquivos.extend(discord.File(caminho, filename=caminho.name) for caminho in provas)
    return view, arquivos


def _botao_atualizar(pedido_id: str):
    """O cliente vê o andamento (o app na conta não consegue mandar DM para ele)."""

    async def acao(interaction: discord.Interaction) -> None:
        pedido = loja.obter(pedido_id)
        if pedido is None or pedido.cliente_id != interaction.user.id:
            return await interaction.response.send_message("Pedido não encontrado.", ephemeral=True)
        try:
            await interaction.response.defer()
        except discord.NotFound:
            return  # o clique chegou depois dos 3 s do Discord: o cliente clica de novo
        _telas[pedido_id] = (interaction, time.time())
        if pedido.estado in ("expirado", "cancelado") and loja.pode_consultar(pedido) == 0:
            try:
                pedido, pagou = await asyncio.to_thread(loja.verificar, pedido_id)
                if pagou:
                    return await _pagamento_confirmado(pedido)
            except EnvioErro:
                pass
        view, arquivos = await _tela_pedido(loja.obter(pedido_id))
        await interaction.edit_original_response(view=view, attachments=arquivos)

    return acao


def _botao_ja_paguei(pedido_id: str):
    async def acao(interaction: discord.Interaction) -> None:
        pedido = loja.obter(pedido_id)
        if pedido is None or pedido.cliente_id != interaction.user.id:
            return await interaction.response.send_message("Pedido não encontrado.", ephemeral=True)
        if pedido.estado != "aguardando":
            await interaction.response.defer()
            view, arquivos = await _tela_pedido(pedido)
            return await interaction.edit_original_response(view=view, attachments=arquivos)
        falta = loja.pode_consultar(pedido)
        if falta > 0:
            return await interaction.response.send_message(
                f"{m('loja_tempo')} Já conferi há pouco. O gateway só deixa consultar de tempos em tempos: "
                f"tente de novo em {int(falta) + 1}s (o bot também confere sozinho).",
                ephemeral=True,
            )
        await interaction.response.defer()
        _telas[pedido_id] = (interaction, time.time())
        try:
            pedido, pagou = await asyncio.to_thread(loja.verificar, pedido_id)
        except EnvioErro as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        if pagou:
            await _pagamento_confirmado(pedido)
        else:
            await interaction.followup.send(
                f"{m('loja_tempo')} O pagamento ainda não apareceu. Se já pagou, espere um pouco: "
                "o bot confere sozinho a cada minuto.",
                ephemeral=True,
            )

    return acao


def _botao_copiar(pedido_id: str):
    async def acao(interaction: discord.Interaction) -> None:
        pedido = loja.obter(pedido_id)
        if pedido is None or pedido.cliente_id != interaction.user.id:
            return await interaction.response.send_message("Pedido não encontrado.", ephemeral=True)
        # Mensagem só com o código: no celular é só segurar e copiar.
        await interaction.response.send_message(pedido.copia_e_cola, ephemeral=True)

    return acao


# ---------------------------------------------------------------- "Pegar o bot grátis"

LINK_BOT = personalizar.LINK_FIXO
LINK_DELIVERY = "https://painel.smokingstore.shop"
LINK_COMUNIDADE = "https://discord.gg/bpgGNwdagm"


def tela_bot_gratis() -> discord.ui.LayoutView:
    """O bot é de graça. O que ele usa para entregar é a conta de cada um no SMK automations."""
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=personalizar.cor("principal"))
    caixa.add_item(discord.ui.TextDisplay(
        f"{m('loja_presente')} **O bot é grátis**\n"
        "Você monta a sua própria loja de Robux com ele, sem mensalidade."
    ))
    caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))
    caixa.add_item(discord.ui.TextDisplay(
        f"{m('loja_estoque')} **Precisa do SMK automations**\n"
        "É o site que guarda as suas contas do Roblox e faz as entregas. "
        "Sem ele o bot não entrega.\n"
        "1. Crie a sua conta no SMK automations e coloque saldo.\n"
        "2. Adicione as suas contas do Roblox com Plus.\n"
        "3. Crie uma chave da API e cole em Configurações, no painel do bot.\n"
        "-# O site cobra só uma taxa por entrega. A entrega prioritária custa o dobro da taxa."
    ))
    linha = discord.ui.ActionRow()
    for rotulo, link in (("Baixar o bot", LINK_BOT), ("Abrir o Delivery", LINK_DELIVERY),
                         ("SystemK1ng", LINK_COMUNIDADE)):
        linha.add_item(discord.ui.Button(label=rotulo, style=discord.ButtonStyle.link, url=link))
    caixa.add_item(linha)
    view.add_item(caixa)
    return view


async def _pegar_bot(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(view=tela_bot_gratis(), ephemeral=True)


def _botao_cancelar(pedido_id: str):
    async def acao(interaction: discord.Interaction) -> None:
        try:
            pedido = await asyncio.to_thread(loja.cancelar, pedido_id, interaction.user.id)
        except EnvioErro as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.defer()
        view, arquivos = await _tela_pedido(pedido)
        await interaction.edit_original_response(view=view, attachments=arquivos)
        if pedido.topico_id:
            await _fechar_topico(pedido)

    return acao


async def _atualizar_cliente(pedido: loja.Pedido, *, dm: bool) -> None:
    """Atualiza a tela do cliente (até 14 min depois do clique) ou manda na DM.
    Compra feita num tópico: tudo aparece no tópico, sem DM."""
    if pedido.topico_id and await _no_topico(pedido, nova=dm):
        return
    tela = _telas.get(pedido.id)
    if tela and time.time() - tela[1] < 14 * 60:
        try:
            view, arquivos = await _tela_pedido(pedido)
            await tela[0].edit_original_response(view=view, attachments=arquivos)
            if not dm:
                return
        except discord.HTTPException:
            pass
    if not dm or _client is None:
        return
    try:
        usuario = await _client.fetch_user(pedido.cliente_id)
        view, arquivos = await _tela_pedido(pedido)
        await usuario.send(view=view, files=arquivos)
    except discord.HTTPException:
        # O bot só manda DM para quem divide um servidor com ele. Quem comprou pela DM da
        # conta recebe o aviso ali mesmo, escrito pela conta.
        aviso = _aviso_curto(pedido)
        if aviso is None:
            return
        chave, texto = aviso
        if (pedido.id, chave) in _avisos_pela_conta:
            return
        import atendimento

        if await atendimento.avisar_cliente(pedido.cliente_id, texto):
            _avisos_pela_conta.add((pedido.id, chave))
        else:
            log.info("Loja: não consegui avisar %s do pedido %s (nem pelo bot, nem pela conta).", pedido.cliente_id, pedido.id)


_avisos_pela_conta: set[tuple[str, str]] = set()


def _na_carteira(pedido: loja.Pedido) -> int:
    return sum(i.falta for i in pedido.itens if i.estado == "carteira")


def _texto_carteira(pedido: loja.Pedido) -> str:
    contas = ", ".join(f"@{i.usuario}" for i in pedido.itens if i.estado == "carteira")
    return _painel().montar(
        "carteira", pedido.cliente_id, pedido, conta=contas, falta=_q(_na_carteira(pedido)),
    )


def _aviso_curto(pedido: loja.Pedido) -> tuple[str, str] | None:
    """(chave, texto) do aviso que a conta manda na DM, ou None se não há o que avisar."""
    painel = _painel()
    if pedido.estado == "entregue" and _na_carteira(pedido):
        return "carteira", _texto_carteira(pedido)
    if pedido.estado in ("entregue", "problema", "pago"):
        return pedido.estado, painel.montar(pedido.estado, pedido.cliente_id, pedido)
    return None


def _painel():
    import painel_discord

    return painel_discord


def _usa_saldo() -> bool:
    return bool(personalizar.saldo_opcao("pagar_com_saldo"))


def _saldo_de(uid: int) -> int:
    import saldo

    return saldo.ver(uid)


def _robux_de(uid: int) -> int:
    import saldo

    return saldo.ver_robux(uid)


async def _abrir_saldo(interaction: discord.Interaction) -> None:
    await _painel().abrir_saldo(interaction)


_AVISO_ARQUIVO = loja.ARQUIVO.parent / "avisos_compra.json"
_AVISO_PADRAO = "{cliente} comprou **{robux} Robux** por **{valor}** para {contas}."


def _ler_aviso() -> dict:
    try:
        dados = json.loads(_AVISO_ARQUIVO.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        dados = {}
    return dados if isinstance(dados, dict) else {}


def _gravar_aviso(canal_id: int | None = None, mensagem: str | None = None, ligar: bool | None = None) -> dict:
    dados = _ler_aviso()
    if mensagem is not None:
        dados["mensagem"] = mensagem.strip()[:500]
    if canal_id is not None:
        dados["canal_id"] = int(canal_id)
    if ligar is False:
        dados["canal_id"] = 0
    _AVISO_ARQUIVO.parent.mkdir(exist_ok=True)
    _AVISO_ARQUIVO.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    return dados


def _modelo_compra() -> str:
    """Legenda do aviso de compra: a do /painel; senão a antiga."""
    if personalizar.mensagem_mudada("compra_publica"):
        return personalizar.mensagem("compra_publica")
    return (_ler_aviso().get("mensagem") or "").strip() or _AVISO_PADRAO


def _texto_compra(pedido: loja.Pedido) -> str:
    return _painel().montar(_modelo_compra(), pedido.cliente_id, pedido)


async def _abrir_menu_do_aviso(interaction: discord.Interaction) -> None:
    """Botão Comprar do aviso de compra: mostra o /menu só para quem clicou."""
    await interaction.response.defer(ephemeral=True, thinking=True)
    await interaction.followup.send(ephemeral=True, **await conteudo_menu())


def _linha_comprar_aviso() -> discord.ui.ActionRow:
    botao = discord.ui.Button(
        label="Comprar Robux", style=discord.ButtonStyle.success,
        emoji=m("loja_carrinho"), custom_id="loja:aviso_comprar",
    )
    botao.callback = _abrir_menu_do_aviso
    linha = discord.ui.ActionRow()
    linha.add_item(botao)
    return linha


def _view_aviso_compra() -> discord.ui.LayoutView:
    """Só para o add_view: os botões dos avisos antigos continuam funcionando após reiniciar."""
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container()
    caixa.add_item(_linha_comprar_aviso())
    view.add_item(caixa)
    return view


async def anunciar_compra(pedido: loja.Pedido) -> None:
    """Manda o cartão da compra entregue no canal escolhido no /painel (Aviso de compra)."""
    if not pedido.valor_centavos:
        return  # pago com Robux da carteira: a compra já foi anunciada no pedido original
    dados = _ler_aviso()
    canal_id = int(dados.get("canal_id") or 0)
    if not canal_id or _client is None:
        return
    canal = _client.get_channel(canal_id)
    if canal is None:
        try:
            canal = await _client.fetch_channel(canal_id)
        except discord.HTTPException:
            log.info("Loja: canal de compras %s não encontrado.", canal_id)
            return
    nome = pedido.cliente_nome or "Cliente"
    foto = pedido.cliente_foto or ""
    try:
        usuario = await _client.fetch_user(pedido.cliente_id)
        nome = usuario.global_name or usuario.display_name or nome
        foto = str(usuario.display_avatar.replace(format="png", size=256).url)
    except (discord.HTTPException, AttributeError):
        pass
    if "discordapp.com" not in foto:
        foto = ""
    import imagens

    png = await asyncio.to_thread(
        imagens.cartao_compra, nome, foto, pedido.robux_total, precos.reais(pedido.valor_centavos / 100),
    )
    view = discord.ui.LayoutView(timeout=None)
    caixa = discord.ui.Container(accent_colour=personalizar.cor("entregue"))
    galeria = discord.ui.MediaGallery()
    galeria.add_item(media="attachment://compra.png")
    caixa.add_item(galeria)
    modelo = _modelo_compra()
    if modelo:
        caixa.add_item(discord.ui.Separator(spacing=discord.enums.SeparatorSpacing.small))
        caixa.add_item(discord.ui.TextDisplay(_texto_compra(pedido)))
    caixa.add_item(_linha_comprar_aviso())
    view.add_item(caixa)
    try:
        await canal.send(view=view, file=_arquivo(png, "compra.png"))
    except discord.HTTPException as exc:
        log.info("Loja: não consegui avisar o canal de compras: %s", exc)


async def _avisar_id(oid: str, texto: str) -> None:
    if _client is None or not str(oid).isdigit():
        return
    try:
        dono = await _client.fetch_user(int(oid))
        await dono.send(texto[:1900])
    except (discord.HTTPException, ValueError):
        pass


def _donos() -> list[str]:
    """Todos os donos do bot (DISCORD_OWNER_ID aceita vários IDs)."""
    achados: list[str] = []
    for parte in re.split(r"[,;\s]+", str(getattr(_bot, "OWNER_ID", "") or "")):
        if parte.isdigit() and parte not in achados:
            achados.append(parte)
    return achados


async def _avisar_dono(texto: str) -> None:
    for dono in _donos():
        await _avisar_id(dono, texto)


async def _mandar_comprovantes_dono(pedido: loja.Pedido) -> None:
    """Manda os prints da transferência na DM do dono quando o pedido fecha entregue."""
    caminhos = _caminhos_comprovante(pedido)
    if not caminhos or not _donos() or _client is None:
        return
    contas = ", ".join(f"@{item.usuario}" for item in pedido.itens)
    for dono in _donos():
        try:
            usuario = await _client.fetch_user(int(dono))
            await usuario.send(
                f"{m('loja_ok')} Comprovante do pedido **{pedido.id}** entregue "
                f"({_q(pedido.robux_total)} Robux para {contas}).",
                files=[discord.File(caminho, filename=caminho.name) for caminho in caminhos],
            )
        except (discord.HTTPException, ValueError):
            log.info("Loja: não consegui mandar o comprovante do pedido %s na DM do dono %s.", pedido.id, dono)


async def _pagamento_confirmado(pedido: loja.Pedido) -> None:
    valor = precos.reais(pedido.valor_centavos / 100)
    if pedido.estado == "problema":
        await _avisar_dono(
            f"{m('plus_nao')} **Pedido {pedido.id} PAGO com problema** ({valor}, pagador: "
            f"{pedido.pagador or '?'}): {pedido.observacao}\nResolva à mão (enviar ou devolver)."
        )
        await _atualizar_cliente(pedido, dm=True)
        return
    await _avisar_dono(
        f"{m('loja_dinheiro')} **Pedido {pedido.id} pago** · {valor} · {_q(pedido.robux_total)} Robux "
        f"· pagador: {pedido.pagador or '?'}. Entregando pela fila."
    )
    await _entregar(pedido.id)
    await _atualizar_cliente(loja.obter(pedido.id), dm=True)


async def _entregar(pedido_id: str) -> None:
    """Põe na fila os itens ainda pendentes de um pedido pago."""
    pedido = loja.obter(pedido_id)
    if pedido is None or pedido.estado != "pago":
        return
    for indice, item in enumerate(pedido.itens):
        if item.estado != "pendente":
            continue
        loja.marcar_item(pedido_id, indice, "na_fila")
        # Só o que falta: numa entrega parcial, o que já saiu não é enviado de novo.
        await _bot.enfileirar_loja(
            item.usuario, item.exibicao, item.falta, item.foto,
            _ao_comecar(pedido_id, indice), _ao_terminar(pedido_id, indice),
            lambda total, i=indice: loja.registrar_saida(pedido_id, i, total),
            loja.codigo_da_entrega(pedido_id, indice),
        )


def _quanto_falta(item: loja.Item) -> str:
    """"106 Robux (já saíram 894 de 1.000)", ou só a quantia quando nada saiu."""
    if not item.enviado:
        return f"{_q(item.falta)} Robux"
    return f"{_q(item.falta)} Robux (já saíram {_q(item.enviado)} de {_q(item.quantidade)})"


def _ao_comecar(pedido_id: str, indice: int):
    async def gancho(_fila_pedido) -> None:
        loja.marcar_item(pedido_id, indice, "enviando")

    return gancho


def _ao_terminar(pedido_id: str, indice: int):
    async def gancho(fila_pedido) -> None:
        ok = fila_pedido.estado == "concluido"
        limite = getattr(fila_pedido, "erro_codigo", "") == "limite_destinatario"
        # Recusa certa da Roblox (nada saiu): o que faltava vira Robux na carteira do cliente.
        certa = limite or loja.falha_certa(fila_pedido.resultado)
        pedido = loja.marcar_item(
            pedido_id, indice,
            "entregue" if ok else "carteira" if certa else "falhou",
            "" if ok else fila_pedido.resultado,
        )
        if pedido is None:
            return
        if ok and getattr(fila_pedido, "prints", None):
            atualizado = loja.guardar_comprovantes(pedido_id, indice, list(fila_pedido.prints))
            if atualizado is not None:
                pedido = atualizado
        if not ok and certa:
            item = pedido.itens[indice]
            await _avisar_dono(
                f"{m('loja_dinheiro')} Pedido **{pedido.id}**: @{item.usuario} não pôde receber "
                f"{_q(item.falta)} Robux. Foram para a carteira de <@{pedido.cliente_id}>."
            )
        if pedido.estado == "entregue":
            await _atualizar_cliente(pedido, dm=True)
            sobra = _na_carteira(pedido)
            extra = f" · {_q(sobra)} Robux na carteira do cliente" if sobra else ""
            await _avisar_dono(f"{m('loja_ok')} Pedido **{pedido.id}** finalizado ({_q(pedido.robux_total)} Robux){extra}.")
            await _mandar_comprovantes_dono(pedido)
            await anunciar_compra(pedido)
            try:
                import feedback

                await feedback.pedir(pedido, _client)
            except Exception:
                log.exception("Feedback: falha ao pedir a avaliação do pedido %s.", pedido.id)
            if pedido.topico_id:
                await _fechar_topico(pedido)
            try:
                await _painel().aplicar_cargos(pedido.cliente_id)
            except Exception:
                log.exception("Cargos: falha ao dar os cargos do pedido %s.", pedido.id)
        elif pedido.estado == "problema":
            await _atualizar_cliente(pedido, dm=True)
            detalhes = "\n".join(
                f"- @{i.usuario}: {i.estado}"
                + (f", faltam {_quanto_falta(i)}. {i.mensagem[:300]}" if i.falta else "")
                for i in pedido.itens
            )
            await _avisar_dono(
                f"{m('plus_nao')} **Pedido {pedido.id} com problema na entrega:**\n{detalhes}\n"
                f"-# Confira o histórico da Roblox. `/reentregar {pedido.id}` envia só o que falta, "
                f"ou `/paracarteira {pedido.id}` manda o que falta para a carteira do cliente."
            )
        else:
            await _atualizar_cliente(pedido, dm=False)

    return gancho


async def _vigiar() -> None:
    """Confere os PIX pendentes (respeitando 1 consulta/min por PIX) e solta os vencidos."""
    while True:
        try:
            if time.time() - _banner["quando"] > 50:
                await _png_loja()
        except Exception:
            log.exception("Loja: não consegui atualizar o banner.")
        try:
            for pedido in await asyncio.to_thread(loja.expirar_vencidos):
                await _atualizar_cliente(pedido, dm=False)
                if pedido.topico_id:
                    await _fechar_topico(pedido)
            if gateways.configurado():
                for pedido_id in await asyncio.to_thread(loja.para_vigiar):
                    try:
                        pedido, pagou = await asyncio.to_thread(loja.verificar, pedido_id)
                    except EnvioErro as exc:
                        log.info("Loja: consulta do pedido %s falhou: %s", pedido_id, exc)
                        continue
                    if pagou:
                        await _pagamento_confirmado(pedido)
                    await asyncio.sleep(1)
        except Exception:
            log.exception("Loja: erro na vigia de pagamentos.")
        try:
            await _painel().vigiar_depositos()
        except Exception:
            log.exception("Saldo: erro na vigia dos depósitos.")
        try:
            await _painel().divulgador_discord.avisar_vendas()
        except Exception:
            log.exception("Comissão: erro ao avisar os divulgadores.")
        try:
            if time.time() - _limpeza_topico["quando"] >= _LIMPEZA_TOPICO:
                _limpeza_topico["quando"] = time.time()
                await _limpar_topicos_inativos()
        except Exception:
            log.exception("Loja: erro ao apagar tópicos inativos.")
        await asyncio.sleep(15)


# ---------------------------------------------------------------- calculadora e pedidos


def _texto_calculo(robux: int | None, reais: float | None) -> str:
    tabela = precos.carregar()
    nome_taxa = precos.texto_taxa(tabela)
    detalhe = f" ({nome_taxa})" if tabela.taxa_pix_modo != "fixo" else ""
    linhas = []
    if robux:
        k = precos.k_para(robux, tabela)
        valor = precos.preco(robux, tabela)
        sub = precos.centavos(valor)
        taxa = precos.taxa_centavos(sub, tabela)
        linhas.append(
            f"{m('loja_robux')} **{_q(robux)} Robux** = {m('loja_dinheiro')} **{precos.reais(valor)}** "
            f"(K {precos.k_texto(k)}) + {precos.reais(taxa / 100)} de taxa do PIX{detalhe} = "
            f"**{precos.reais(precos.com_taxa(robux, tabela))}**"
        )
    if reais:
        r = precos.robux_por_reais(reais, tabela)
        linhas.append(
            f"{m('loja_dinheiro')} **{precos.reais(reais)}** compra {m('loja_robux')} **{precos.k_texto(r)} Robux**"
        )
    linhas.append(
        f"-# K = reais por 1.000 Robux · taxa do PIX de {nome_taxa} por pedido"
    )
    return "\n".join(linhas)


class ModalCalculadora(discord.ui.Modal, title="Calcular preço"):
    robux = discord.ui.Label(
        text="Quantos Robux? (opcional)",
        component=discord.ui.TextInput(placeholder="ex.: 750", required=False, max_length=7),
    )
    reais = discord.ui.Label(
        text="Ou quantos reais? (opcional)",
        component=discord.ui.TextInput(placeholder="ex.: 50", required=False, max_length=10),
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        r = str(self.robux.component.value or "").strip().replace(".", "")
        v = str(self.reais.component.value or "").strip().replace("R$", "").replace(".", "").replace(",", ".")
        try:
            robux = int(r) if r else None
            reais = float(v) if v else None
        except ValueError:
            return await interaction.response.send_message("Use só números.", ephemeral=True)
        if not robux and not reais:
            return await interaction.response.send_message("Preencha os Robux ou os reais.", ephemeral=True)
        await interaction.response.send_message(_texto_calculo(robux, reais), ephemeral=True)


async def _abrir_calculadora(interaction: discord.Interaction) -> None:
    await interaction.response.send_modal(ModalCalculadora())


class MenuPedidos(discord.ui.LayoutView):
    """Lista os pedidos do cliente. Ao escolher um, abre o andamento e o comprovante."""

    def __init__(self, uid: int, pedidos: list[loja.Pedido]) -> None:
        super().__init__(timeout=900)
        self.uid = uid
        caixa = discord.ui.Container(accent_colour=personalizar.cor("principal"))
        caixa.add_item(discord.ui.TextDisplay(
            f"{m('loja_sacola')} **Seus pedidos**\n"
            "-# Escolha um pedido para ver o andamento e o comprovante."
        ))
        seletor = discord.ui.Select(
            placeholder="Abrir um pedido",
            options=[
                discord.SelectOption(
                    label=f"{p.id} · {_q(p.robux_total)} Robux"[:100],
                    description=ESTADOS[p.estado][3][:100],
                    value=p.id,
                    emoji=m(ESTADOS[p.estado][2]),
                )
                for p in pedidos[:25]
            ],
        )
        seletor.callback = self._abrir
        linha = discord.ui.ActionRow()
        linha.add_item(seletor)
        caixa.add_item(linha)
        self.add_item(caixa)

    async def _abrir(self, interaction: discord.Interaction) -> None:
        pedido_id = ((interaction.data or {}).get("values") or [""])[0]
        pedido = loja.obter(pedido_id)
        if pedido is None or pedido.cliente_id != interaction.user.id or interaction.user.id != self.uid:
            return await interaction.response.send_message("Pedido não encontrado.", ephemeral=True)
        await interaction.response.defer()
        _telas[pedido.id] = (interaction, time.time())
        if pedido.estado == "aguardando":
            view, arquivo = await _tela_pix(pedido)
            await interaction.edit_original_response(view=view, attachments=[arquivo])
            return
        view, arquivos = await _tela_pedido(pedido)
        await interaction.edit_original_response(view=view, attachments=arquivos)


async def _meus_pedidos(interaction: discord.Interaction) -> None:
    pedidos = loja.do_cliente(interaction.user.id)
    if not pedidos:
        return await interaction.response.send_message(
            f"{m('loja_sacola')} Você ainda não fez pedidos. Clique em **Comprar Robux** para começar.",
            ephemeral=True,
        )
    await interaction.response.defer(ephemeral=True, thinking=True)
    await interaction.followup.send(view=MenuPedidos(interaction.user.id, pedidos), ephemeral=True)


# ---------------------------------------------------------------- comandos


def registrar(client: discord.Client, bot_modulo) -> None:
    """Cria os comandos da loja (chamado pelo bot.py antes de publicar os comandos)."""
    global _client, _bot
    _client, _bot = client, bot_modulo
    arvore = client.tree
    # Servidor, DM do bot e DMs entre pessoas.
    todos = dict(guilds=True, dms=True, private_channels=True)

    @arvore.command(name="menu", description="Mostra a loja de Robux nesta conversa (para o cliente comprar)")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    async def menu(interaction: discord.Interaction) -> None:
        # Público: você usa /menu na DM com o cliente e o painel aparece para os dois.
        # O carrinho e o PIX que o cliente abrir pelos botões aparecem só para ele.
        # A primeira resposta sai sem o arquivo: subir a imagem passa de 3 segundos
        # e o Discord descarta o comando (Unknown interaction). O painel dessa
        # resposta também não cita loja.png (Invalid Form Body). O banner entra
        # na edição, arquivo e referência no mesmo pedido.
        await interaction.response.send_message(view=view_inicial_menu())
        if personalizar.menu_imagem() != "padrao":
            return
        try:
            png = _banner["png"] or await _png_loja()
            view, arquivo = completar_menu(png)
            await interaction.edit_original_response(view=view, attachments=[arquivo])
        except Exception as exc:
            log.info("Loja: o /menu saiu sem o banner (%s).", exc)

    @arvore.command(name="calcular", description="Calcula o preço em reais ou quantos Robux um valor compra")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    @app_commands.describe(robux="Quantidade de Robux", reais="Valor em reais")
    async def calcular(
        interaction: discord.Interaction,
        robux: app_commands.Range[int, 1, 1000000] | None = None,
        reais: app_commands.Range[float, 0.01, 100000.0] | None = None,
    ) -> None:
        if not robux and not reais:
            return await interaction.response.send_modal(ModalCalculadora())
        await interaction.response.send_message(_texto_calculo(robux, reais))

    @arvore.command(name="comprar", description="Abre o carrinho para comprar Robux")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    async def comprar(interaction: discord.Interaction) -> None:
        await abrir_carrinho(interaction)

    @arvore.command(name="meuspedidos", description="Seus pedidos de Robux")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    async def meuspedidos(interaction: discord.Interaction) -> None:
        await _meus_pedidos(interaction)

    import painel_discord

    painel_discord.registrar(client, bot_modulo)

    @arvore.command(name="reentregar", description="(Dono) Põe de novo na fila um pedido pago que deu problema")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    @app_commands.describe(pedido="Código do pedido, ex.: SS-A6FAED")
    async def reentregar_cmd(interaction: discord.Interaction, pedido: str) -> None:
        if not _bot._dono(interaction):
            return await interaction.response.send_message("Só o dono pode usar.", ephemeral=True)
        try:
            p = await reentregar(pedido.strip().upper())
        except EnvioErro as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.send_message(
            f"{m('loja_presente')} `{p.id}` voltou para a fila: "
            + ", ".join(
                f"@{i.usuario} vai receber {_quanto_falta(i)}"
                for i in p.itens if i.estado not in ("entregue", "carteira")
            ),
            ephemeral=True,
        )

    @arvore.command(name="paracarteira", description="(Dono) Manda para a carteira do cliente os Robux que não saíram")
    @app_commands.describe(pedido="Código do pedido, ex.: SS-1A2B3C")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    async def paracarteira_cmd(interaction: discord.Interaction, pedido: str) -> None:
        if not _bot._dono(interaction):
            return await interaction.response.send_message("Só o dono pode usar.", ephemeral=True)
        try:
            p, total = await mandar_para_carteira(pedido.strip().upper())
        except EnvioErro as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.send_message(
            f"{m('loja_dinheiro')} `{p.id}`: {_q(total)} Robux foram para a carteira de <@{p.cliente_id}>.",
            ephemeral=True,
        )

    @arvore.command(name="pedidos", description="(Dono) Gerenciar pendentes, entregas, Pix e carteiras")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    async def pedidos(interaction: discord.Interaction) -> None:
        if not _bot._dono(interaction):
            return await interaction.response.send_message("Só o dono da loja pode usar.", ephemeral=True)
        view = GestorPedidos(interaction.user.id)
        await interaction.response.send_message(embed=view.embed, view=view, ephemeral=True)

    @arvore.command(name="carteiras", description="(Dono) Consultar extrato e ajustar reais ou Robux de um cliente")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    @app_commands.describe(cliente="Cliente da loja")
    async def carteiras(interaction: discord.Interaction, cliente: discord.User) -> None:
        if not _bot._dono(interaction):
            return await interaction.response.send_message("Só o dono pode usar.", ephemeral=True)
        await interaction.response.send_message(view=_painel().TelaSaldo(interaction.user.id, cliente.id, admin=True),ephemeral=True)


class GestorPedidos(discord.ui.View):
    """Fila privada do dono. Cada ação relê o pedido e confirma o estado atual."""
    filtros = {"pendentes": ("Pendentes", ("problema", "pago", "aguardando")),
               "problema": ("Com problema", ("problema",)),
               "pago": ("Em entrega", ("pago",)),
               "aguardando": ("Aguardando Pix", ("aguardando",)),
               "todos": ("Histórico", ())}

    def __init__(self, uid, filtro="pendentes", pagina=0, pedido_id=None, confirmar=None):
        super().__init__(timeout=600)
        self.uid, self.filtro, self.pagina, self.pedido_id = uid, filtro, pagina, pedido_id
        self.embed = discord.Embed(colour=ROXO)
        if pedido_id and (p := loja.obter(pedido_id)):
            self.detalhe(p, confirmar)
        else:
            self.lista()

    async def interaction_check(self, i):
        if i.user.id == self.uid and _bot._dono(i):
            return True
        await i.response.send_message("Somente o dono que abriu a fila pode usá-la.", ephemeral=True)
        return False

    def botao(self, texto, funcao, linha=2, estilo=discord.ButtonStyle.secondary, desativado=False):
        b = discord.ui.Button(label=texto, style=estilo, row=linha, disabled=desativado)
        b.callback = funcao
        self.add_item(b)

    def abrir(self, pagina=None, pedido=None, confirmar=None):
        async def navegar(i):
            v = GestorPedidos(self.uid, self.filtro, self.pagina if pagina is None else pagina, pedido, confirmar)
            await i.response.edit_message(embed=v.embed, view=v)
        return navegar

    def lista(self):
        nome, estados = self.filtros[self.filtro]
        pedidos = [p for p in loja.recentes(None) if not estados or p.estado in estados]
        if estados:
            pedidos.sort(key=lambda p: (estados.index(p.estado), p.criado))
        paginas = max(1, (len(pedidos)+7)//8)
        self.pagina = min(max(0,self.pagina),paginas-1)
        fatia = pedidos[self.pagina*8:self.pagina*8+8]
        self.embed.title = f"{m('loja_sacola')} Pedidos · {nome} ({len(pedidos)})"
        self.embed.set_footer(text=f"Página {self.pagina+1} de {paginas}")
        filtro = discord.ui.Select(row=0, options=[
            discord.SelectOption(label=titulo, value=k, default=k==self.filtro)
            for k,(titulo,_) in self.filtros.items()])
        async def filtrar(i):
            self.filtro = filtro.values[0]
            await self.abrir(0)(i)
        filtro.callback = filtrar
        self.add_item(filtro)
        if fatia:
            campos = []
            for p in fatia:
                estado = ESTADOS[p.estado][0]
                self.embed.add_field(name=f"{p.id} · {estado}", value=(
                    f"<@{p.cliente_id}> · {_q(p.robux_total)} Robux · {precos.reais(p.valor_centavos/100)} · <t:{int(p.criado)}:R>"),inline=False)
                campos.append(discord.SelectOption(label=f"{p.id} · {_q(p.robux_total)} Robux"[:100],
                    description=f"{estado} · {p.cliente_nome}"[:100], value=p.id))
            sel = discord.ui.Select(placeholder="Gerenciar pedido",row=1,options=campos)
            async def selecionar(i):
                await self.abrir(pedido=sel.values[0])(i)
            sel.callback = selecionar
            self.add_item(sel)
        else:
            self.embed.description = "Nenhum pedido neste filtro."
        self.botao("Anterior",self.abrir(self.pagina-1),desativado=self.pagina==0)
        self.botao("Atualizar",self.abrir(),estilo=discord.ButtonStyle.primary)
        self.botao("Próxima",self.abrir(self.pagina+1),desativado=self.pagina+1>=paginas)

    def detalhe(self,p,confirmar):
        estado, cor, _, _ = ESTADOS[p.estado]
        self.embed.title=f"Pedido {p.id} · {estado}"
        self.embed.colour=cor
        self.embed.description=(f"<@{p.cliente_id}> · {_q(p.robux_total)} Robux · "
            f"{precos.reais(p.valor_centavos/100)}\n<t:{int(p.criado)}:f>\n"
            + discord.utils.escape_mentions(p.observacao or "")[:300])
        for item in p.itens[:18]:
            self.embed.add_field(name=f"@{item.usuario} · {item.estado}",
                value=f"{_q(item.quantidade)} Robux · {item.estado}" + ("" if item.estado in ("entregue","carteira") else f" · faltam {_q(item.falta)}") + "\n"+discord.utils.escape_mentions(item.mensagem or "")[:130],inline=False)
        self.botao("Voltar",self.abrir(),0)
        self.botao("Atualizar",self.abrir(pedido=p.id),0)
        async def carteira(i):
            await i.response.send_message(view=_painel().TelaSaldo(self.uid,p.cliente_id,admin=True),ephemeral=True)
        self.botao("Carteira do cliente",carteira,0,discord.ButtonStyle.primary)
        if p.estado=="aguardando":
            self.botao("Conferir Pix",self.executar("pix"),1)
            self.botao("Cancelar Pix pendente",self.abrir(pedido=p.id,confirmar="cancelar"),1)
        if p.estado=="pago" and any(x.estado=="pendente" for x in p.itens):
            self.botao("Retomar pendentes",self.executar("retomar"),1)
        if p.estado=="problema" and p.pago_em and not (p.observacao or "").startswith("Valor pago") and any(x.estado=="falhou" for x in p.itens):
            self.botao("Reenviar o restante",self.abrir(pedido=p.id,confirmar="reenviar"),1)
            self.botao("Já entreguei",self.abrir(pedido=p.id,confirmar="manual"),1)
            self.botao("Creditar restante",self.abrir(pedido=p.id,confirmar="creditar"),1)
        if confirmar:
            texto={"manual":"Confirmar que você já entregou todos os itens com falha? Isso encerra o pedido sem enviar Robux.", "reenviar":"Reenviar apenas os Robux que faltam?", "creditar":"Converter o restante em Robux na carteira do cliente?",
                   "cancelar":"Cancelar este pedido se o Pix ainda não foi recebido?"}[confirmar]
            self.embed.add_field(name="Confirme antes de prosseguir",value=texto+(" Confira primeiro o histórico da Roblox." if confirmar!="cancelar" else ""),inline=False)
            self.botao("Confirmar",self.executar(confirmar),2,discord.ButtonStyle.danger)
            self.botao("Desistir",self.abrir(pedido=p.id),2)

    def executar(self,acao):
        async def executar(i):
            await i.response.defer()
            pid=self.pedido_id
            if pid in _acoes_dono:
                return await i.followup.send("Este pedido está sendo conferido.",ephemeral=True)
            _acoes_dono.add(pid)
            try:
                p=loja.obter(pid)
                if not p:
                    raise EnvioErro("Pedido não encontrado.")
                if acao in ("cancelar","pix") and p.estado=="aguardando":
                    atual,pagou=await asyncio.to_thread(loja.verificar,pid,forcar=True)
                    if pagou:
                        await _pagamento_confirmado(atual)
                    elif acao=="cancelar" and atual.estado=="aguardando":
                        atual=await asyncio.to_thread(loja.cancelar,pid,p.cliente_id)
                        await _atualizar_cliente(atual,dm=False)
                        if atual.topico_id:
                            await _fechar_topico(atual)
                elif acao=="retomar" and p.estado=="pago":
                    await _entregar(pid)
                elif acao in ("reenviar","creditar","manual") and p.estado=="problema" and p.pago_em and not (p.observacao or "").startswith("Valor pago"):
                    if acao=="manual":
                        final, = await asyncio.to_thread(loja.registrar_entregas_manuais,[pid])
                        loja.esquecer_estoque()
                        await _atualizar_cliente(final,dm=True)
                        if final.topico_id:
                            await _fechar_topico(final)
                    elif acao=="reenviar":
                        await reentregar(pid)
                    else:
                        await mandar_para_carteira(pid)
                else:
                    raise EnvioErro("O estado do pedido mudou. Confira os dados atualizados.")
            except EnvioErro as exc:
                await i.followup.send(str(exc)[:500],ephemeral=True)
            finally:
                _acoes_dono.discard(pid)
                v=GestorPedidos(self.uid,self.filtro,self.pagina,pid)
                await i.edit_original_response(embed=v.embed,view=v)
        return executar


_acoes_dono: set[str] = set()


PALAVRAS_MENU = {"menu", "loja", "comprar", "robux", "!menu", "/menu"}


async def mandar_menu_dm(usuario: discord.abc.User) -> None:
    await usuario.send(**await conteudo_menu())


async def _ao_receber_mensagem(mensagem: discord.Message) -> None:
    """No privado do bot, "menu" abre a loja. O nick novo só entra pelo botão."""
    if mensagem.author.bot or mensagem.guild is not None:
        return
    if mensagem.content.strip().casefold() not in PALAVRAS_MENU:
        return
    try:
        await mandar_menu_dm(mensagem.author)
    except discord.HTTPException:
        log.info("Loja: não consegui responder o menu na DM de %s.", mensagem.author.id)


async def mandar_para_carteira(pedido_id: str, indice: int | None = None) -> tuple[loja.Pedido, int]:
    """Dono conferiu na Roblox que não saiu: o que falta vira Robux na carteira do cliente."""
    pedido, total = await asyncio.to_thread(loja.para_carteira, pedido_id, indice)
    await _atualizar_cliente(pedido, dm=True)
    if pedido.estado == "entregue" and pedido.topico_id:
        await _fechar_topico(pedido)
    return pedido, total


async def reentregar(pedido_id: str) -> loja.Pedido:
    """Volta os itens com falha de um pedido pago para a fila (dono confirmou)."""
    if _client is None:
        raise EnvioErro("Ligue o bot (iniciar.bat) para reentregar.")
    pedido = await asyncio.to_thread(loja.reabrir, pedido_id)
    await _entregar(pedido_id)
    await _avisar_dono(f"{m('loja_presente')} Pedido **{pedido_id}** voltou para a fila de entrega.")
    return pedido


async def iniciar() -> None:
    """No on_ready: painel persistente, retoma entregas e liga a vigia dos PIX."""
    global _iniciado, _vigia
    if _iniciado:
        return
    _iniciado = True
    _client.add_view(PainelLoja(todos=True))
    _client.add_view(_view_aviso_compra())
    import feedback

    _client.add_dynamic_items(feedback.BotaoEstrela)
    try:
        await _png_loja(forcar=True)  # /menu já sai com o banner pronto
    except Exception:
        log.exception("Loja: não consegui gerar o banner.")
    _client.add_listener(_ao_receber_mensagem, "on_message")
    for pedido in await asyncio.to_thread(loja.recuperar_apos_reinicio):
        if pedido.estado == "problema":
            await _avisar_dono(
                f"{m('plus_nao')} Pedido **{pedido.id}**: o bot reiniciou no meio da entrega. "
                "Confira o histórico da Roblox e finalize à mão."
            )
    for pedido_id in {pid for pid, _i in await asyncio.to_thread(loja.itens_para_entregar)}:
        await _entregar(pedido_id)
    # Pedidos antigos que esperavam outro nick: o que falta vai para a carteira do cliente.
    for pedido in await asyncio.to_thread(loja.recentes, 500):
        if pedido.estado == "pago" and any(i.estado == "aguardando_nick" for i in pedido.itens):
            try:
                pedido, _total = await asyncio.to_thread(loja.para_carteira, pedido.id)
            except EnvioErro:
                continue
            await _atualizar_cliente(pedido, dm=True)
    if not gateways.configurado():
        log.info("Loja: nenhum gateway de pagamento configurado; a loja abre mas não gera PIX.")
    try:
        await asyncio.to_thread(_painel().divulgador_discord.comissoes.retomar)
    except Exception:  # a vigia dos PIX precisa ligar de qualquer jeito
        log.exception("Comissão: não consegui terminar um saque para a carteira. Tento de novo ao reiniciar.")
    _vigia = asyncio.get_running_loop().create_task(_vigiar())
