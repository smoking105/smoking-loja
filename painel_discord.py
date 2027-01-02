"""/painel (dono) e /saldo (clientes) no Discord.

/painel   cores, tema dos emojis, mensagens com variáveis, saldo e cargos do servidor
/saldo    saldo do cliente, extrato e depósito por PIX. O dono vê e ajusta o de qualquer um.
Cargos    comprador (1ª compra entregue) e faixas por valor gasto, por servidor.
"""

from __future__ import annotations

import asyncio
import io
import logging
import time

import discord
from discord import app_commands

import divulgador_discord
import entrega_api
import feedback
import loja
import personalizar
import precos
import saldo
from fluxo import EnvioErro

_client: discord.Client | None = None
_bot = None
_telas_deposito: dict[str, tuple[discord.Interaction, float]] = {}
_aviso_permissao: dict[int, float] = {}
log = logging.getLogger("bot")

PEQUENO = discord.enums.SeparatorSpacing.small


def m(nome: str) -> str:
    return _bot._marca(nome)


def _reais(centavos: int) -> str:
    return precos.reais(centavos / 100)


def _q(valor: int) -> str:
    return f"{valor:,}".replace(",", ".")


def _ler_reais(texto: str) -> int:
    """'25', '25,50', 'R$ 1.000,00' -> centavos. ValueError se não for valor."""
    limpo = str(texto or "").upper().replace("R$", "").strip().replace(" ", "")
    if "," in limpo:
        limpo = limpo.replace(".", "").replace(",", ".")
    valor = round(float(limpo) * 100)
    if valor <= 0:
        raise ValueError
    return int(valor)


# ---------------------------------------------------------------- mensagens


def montar(chave: str, cliente_id: int | None = None, pedido: loja.Pedido | None = None, **extra) -> str:
    """Mensagem personalizada com todas as variáveis do cliente e do pedido."""
    valores: dict = {}
    if cliente_id:
        gasto, compras = loja.gasto_do_cliente(cliente_id)
        valores.update(
            cliente=f"<@{cliente_id}>",
            saldo=_reais(saldo.ver(cliente_id)),
            carteira=_q(saldo.ver_robux(cliente_id)),
            gasto=_reais(gasto),
            compras=compras,
        )
    if pedido is not None:
        valores.update(
            nome=pedido.cliente_nome or "cliente",
            pedido=pedido.id,
            robux=_q(pedido.robux_total),
            valor=_reais(pedido.valor_centavos),
            contas=", ".join(f"@{i.usuario}" for i in pedido.itens) or "—",
        )
    valores.update(extra)
    return personalizar.montar(chave, emoji=m, **valores)


def _exemplo(chave: str, interaction: discord.Interaction) -> str:
    """Prévia com dados de exemplo."""
    return personalizar.montar(
        chave,
        emoji=m,
        cliente=interaction.user.mention,
        nome=interaction.user.display_name,
        pedido="SS-EXEMPLO",
        robux="1.000",
        valor="R$ 45,00",
        contas="@exemplo_roblox",
        conta="exemplo_roblox",
        falta="500",
        saldo="R$ 12,50",
        carteira="300",
        gasto="R$ 320,00",
        compras="7",
        cargo="Cliente VIP",
        servidor=interaction.guild.name if interaction.guild else "Seu servidor",
    )


async def avisar_cliente(cliente_id: int, texto: str) -> bool:
    """DM pelo bot. Se o bot não alcança a pessoa, a conta da loja manda na DM dela."""
    if _client is not None:
        try:
            usuario = await _client.fetch_user(cliente_id)
            await usuario.send(texto)
            return True
        except discord.HTTPException:
            pass
    try:
        import atendimento

        return bool(await atendimento.avisar_cliente(cliente_id, texto))
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------- cargos


async def _avisar_sem_permissao(guild: discord.Guild, detalhe: str) -> None:
    if time.time() - _aviso_permissao.get(guild.id, 0) < 3600:
        return
    _aviso_permissao[guild.id] = time.time()
    import loja_discord

    await loja_discord._avisar_dono(
        f"{m('plus_nao')} Não consegui dar cargos em **{guild.name}**: {detalhe} "
        "Dê ao bot a permissão **Gerenciar cargos** e deixe o cargo do bot **acima** dos cargos da loja."
    )


async def aplicar_cargos(cliente_id: int, avisar: bool = True) -> list[str]:
    """Dá o cargo de comprador e o da faixa de gasto em cada servidor configurado.

    Devolve os nomes dos cargos de faixa novos (para o aviso ao cliente).
    """
    if _client is None:
        return []
    gasto, compras = await asyncio.to_thread(loja.gasto_do_cliente, cliente_id)
    ganhos: list[tuple[discord.Guild, discord.Role]] = []
    for guild_id in personalizar.servidores():
        guild = _client.get_guild(guild_id)
        if guild is None:
            continue
        ter, tirar = personalizar.cargos_para(guild_id, gasto, compras)
        if not ter and not tirar:
            continue
        membro = guild.get_member(cliente_id)
        if membro is None:
            try:
                membro = await guild.fetch_member(cliente_id)
            except discord.HTTPException:
                continue  # a pessoa não está nesse servidor
        atuais = {r.id for r in membro.roles}
        dar = [r for r in (guild.get_role(c) for c in ter if c not in atuais) if r is not None]
        tirar_cargos = [r for r in (guild.get_role(c) for c in tirar if c in atuais) if r is not None]
        try:
            if dar:
                await membro.add_roles(*dar, reason="Loja: cargo de comprador / gasto")
            if tirar_cargos:
                await membro.remove_roles(*tirar_cargos, reason="Loja: subiu de faixa de gasto")
        except discord.Forbidden:
            await _avisar_sem_permissao(guild, "o Discord recusou (falta permissão ou o cargo está acima do bot).")
            continue
        except discord.HTTPException as exc:
            log.info("Cargos: falha em %s para %s: %s", guild.name, cliente_id, exc)
            continue
        faixas = {c for _m, c in personalizar.servidor(guild_id)["faixas"]}
        for cargo in dar:
            from registro import passo

            passo(f"Cargos: {cliente_id} ganhou {cargo.name} em {guild.name}.")
            if cargo.id in faixas:
                ganhos.append((guild, cargo))
    if avisar and ganhos:
        guild, cargo = ganhos[-1]
        await avisar_cliente(
            cliente_id, montar("cargo", cliente_id, cargo=cargo.name, servidor=guild.name)
        )
    return [c.name for _g, c in ganhos]


async def sincronizar_cargos(guild: discord.Guild) -> tuple[int, int]:
    """Aplica os cargos a todos que já compraram. (clientes vistos, no servidor)."""
    clientes = await asyncio.to_thread(loja.compradores)
    no_servidor = 0
    for cliente_id in clientes:
        if guild.get_member(cliente_id) is None:
            try:
                await guild.fetch_member(cliente_id)
            except discord.HTTPException:
                continue
        no_servidor += 1
        await aplicar_cargos(cliente_id, avisar=False)
        await asyncio.sleep(0.4)
    return len(clientes), no_servidor


def _checar_cargo(guild: discord.Guild, cargo: discord.Role) -> str:
    """Motivo para o bot não conseguir dar esse cargo, ou ''."""
    eu = guild.me
    if eu is None:
        return ""
    if not eu.guild_permissions.manage_roles:
        return "o bot não tem a permissão **Gerenciar cargos** neste servidor."
    if cargo >= eu.top_role:
        return f"o cargo **{cargo.name}** está acima do cargo do bot. Arraste o cargo do bot para cima."
    if cargo.managed or cargo.is_default():
        return f"o cargo **{cargo.name}** não pode ser dado por bots."
    return ""


# ---------------------------------------------------------------- saldo e depósito


def _linha_extrato(item: dict) -> str:
    delta = int(item.get("delta") or 0)
    sinal = "+" if delta >= 0 else "−"
    quando = int(item.get("quando") or 0)
    valor = saldo.texto_valor(abs(delta), item.get("moeda") or "reais")
    return f"`{sinal}{valor}` {item.get('motivo', '')} · <t:{quando}:d>"


class TelaSaldo(discord.ui.LayoutView):
    def __init__(self, dono_da_tela: int, cliente_id: int, aviso: str = "", admin: bool = False) -> None:
        super().__init__(timeout=900)
        self.dono_da_tela = dono_da_tela
        self.cliente_id = cliente_id
        valor = saldo.ver(cliente_id)
        robux = saldo.ver_robux(cliente_id)
        gasto, compras = loja.gasto_do_cliente(cliente_id)
        caixa = discord.ui.Container(accent_colour=personalizar.cor("saldo"))
        quem = "Sua carteira" if cliente_id == dono_da_tela else f"Carteira de <@{cliente_id}>"
        linhas = []
        if aviso:
            linhas.append(aviso)
        linhas.append(f"## {m('loja_dinheiro')} {quem}")
        linhas.append(f"{m('loja_robux')} **{_q(robux)} Robux** · {m('loja_dinheiro')} **{_reais(valor)}**")
        linhas.append(f"-# {m('loja_sacola')} {compras} pedido(s) entregue(s) · total gasto {_reais(gasto)}")
        if personalizar.saldo_opcao("pagar_com_saldo"):
            linhas.append(
                "-# No carrinho: **Usar Robux da carteira** entrega os seus Robux em qualquer @username, "
                "e **Pagar com saldo** usa os reais (sem PIX e sem a taxa do PIX)."
            )
        caixa.add_item(discord.ui.TextDisplay("\n".join(linhas)))
        extrato = saldo.extrato(cliente_id, 8)
        if extrato:
            caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
            caixa.add_item(discord.ui.TextDisplay(
                "**Extrato**\n" + "\n".join(_linha_extrato(i) for i in extrato)
            ))
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        linha = discord.ui.ActionRow()
        if cliente_id == dono_da_tela:
            depositar = discord.ui.Button(label="Depositar", style=discord.ButtonStyle.success, emoji=m("loja_pix"))
            depositar.callback = self._depositar
            linha.add_item(depositar)
            usar = discord.ui.Button(label="Usar na loja", style=discord.ButtonStyle.primary, emoji=m("loja_carrinho"))
            usar.callback = self._usar
            linha.add_item(usar)
        atualizar = discord.ui.Button(label="Atualizar", style=discord.ButtonStyle.secondary, emoji=m("loja_tempo"))
        atualizar.callback = self._atualizar
        linha.add_item(atualizar)
        if admin:
            ajustar = discord.ui.Button(label="Ajustar saldo", style=discord.ButtonStyle.primary, emoji=m("loja_calc"))
            ajustar.callback = self._ajustar
            linha.add_item(ajustar)
        if cliente_id == dono_da_tela and divulgador_discord.eh_divulgador(cliente_id):
            comissao = discord.ui.Button(label="Minhas comissões", style=discord.ButtonStyle.secondary, emoji=m("loja_presente"))
            comissao.callback = divulgador_discord.abrir
            linha.add_item(comissao)
        self.admin = admin
        caixa.add_item(linha)
        self.add_item(caixa)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.dono_da_tela:
            await interaction.response.send_message("Essa tela é de outra pessoa.", ephemeral=True)
            return False
        return True

    async def _atualizar(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(view=TelaSaldo(self.dono_da_tela, self.cliente_id, admin=self.admin))

    async def _depositar(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalDeposito())

    async def _usar(self, interaction: discord.Interaction) -> None:
        import loja_discord

        await loja_discord.abrir_carrinho(interaction)

    async def _ajustar(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalAjuste(self.cliente_id))


class ModalDeposito(discord.ui.Modal, title="Depositar na carteira"):
    robux = discord.ui.Label(
        text="Quantos Robux? (ou deixe vazio)",
        description="Cobrado pela tabela da loja. Os Robux ficam na carteira até você usar.",
        component=discord.ui.TextInput(placeholder="ex.: 1000", max_length=7, required=False),
    )
    valor = discord.ui.Label(
        text="Ou quantos reais? (R$)",
        description="A taxa do PIX aparece no QR. A carteira recebe o valor cheio.",
        component=discord.ui.TextInput(placeholder="ex.: 25,00", max_length=10, required=False),
    )

    async def on_submit(self, interaction: discord.Interaction) -> None:
        bruto_robux = str(self.robux.component.value or "").strip().replace(".", "")
        bruto_reais = str(self.valor.component.value or "").strip()
        robux = centavos = 0
        if bruto_robux and bruto_reais:
            return await interaction.response.send_message(
                "Preencha só um: Robux **ou** reais.", ephemeral=True
            )
        if bruto_robux:
            if not bruto_robux.isdigit() or int(bruto_robux) <= 0:
                return await interaction.response.send_message("Digite a quantidade de Robux, ex.: 1000.", ephemeral=True)
            robux = int(bruto_robux)
        else:
            try:
                centavos = _ler_reais(bruto_reais)
            except ValueError:
                return await interaction.response.send_message(
                    "Digite quantos Robux, ex.: 1000, ou um valor em reais, ex.: 25,00.", ephemeral=True
                )
        await interaction.response.defer(ephemeral=True, thinking=True)
        nome = interaction.user.global_name or interaction.user.display_name or str(interaction.user)
        try:
            deposito = await asyncio.to_thread(
                saldo.criar_deposito, interaction.user.id, nome, centavos, robux
            )
        except EnvioErro as exc:
            return await interaction.followup.send(f"{m('plus_nao')} {exc}", ephemeral=True)
        except Exception:
            log.exception("Saldo: erro ao criar o PIX do depósito.")
            return await interaction.followup.send(
                f"{m('plus_nao')} Não consegui gerar o PIX agora. Tente de novo.", ephemeral=True
            )
        view, arquivos = _tela_deposito(deposito)
        await interaction.followup.send(view=view, files=arquivos, ephemeral=True)
        _telas_deposito[deposito.id] = (interaction, time.time())
        import loja_discord

        await loja_discord._avisar_dono(
            f"{m('loja_tempo')} Depósito **{deposito.id}** de {interaction.user.mention}: "
            f"{_no_deposito(deposito)} (aguardando PIX)"
        )


def _no_deposito(deposito: saldo.Deposito) -> str:
    """O que o depósito põe na carteira."""
    if deposito.robux:
        return f"{_q(deposito.robux)} Robux ({_reais(deposito.valor_centavos)})"
    return _reais(deposito.valor_centavos)


class ModalAjuste(discord.ui.Modal, title="Ajustar carteira"):
    valor = discord.ui.Label(
        text="Valor. Negativo tira",
        description="Em reais (10,00), ou em Robux com 'rbx' no fim (500 rbx, -200 rbx)",
        component=discord.ui.TextInput(placeholder="ex.: 10,00 ou -5,00 ou 500 rbx", max_length=16),
    )
    motivo = discord.ui.Label(
        text="Motivo (aparece no extrato)",
        component=discord.ui.TextInput(placeholder="ex.: bônus, reembolso", max_length=100, required=False),
    )

    def __init__(self, cliente_id: int) -> None:
        super().__init__()
        self.cliente_id = cliente_id

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not _bot._dono(interaction):
            return await interaction.response.send_message("Só o dono pode ajustar carteiras.",ephemeral=True)
        bruto = str(self.valor.component.value or "").strip()
        negativo = bruto.startswith("-")
        motivo = str(self.motivo.component.value or "").strip() or "Ajuste da loja"
        if bruto.casefold().rstrip(" .").endswith(("rbx", "robux")):
            numero = bruto.casefold().replace("robux", "").replace("rbx", "").strip(" .+-").replace(".", "")
            if not numero.isdigit() or not int(numero):
                return await interaction.response.send_message("Ex.: 500 rbx ou -200 rbx.", ephemeral=True)
            robux = -int(numero) if negativo else int(numero)
            try:
                novo = await asyncio.to_thread(saldo.ajustar_robux, self.cliente_id, robux, motivo)
            except EnvioErro as exc:
                return await interaction.response.send_message(str(exc), ephemeral=True)
            return await interaction.response.edit_message(view=TelaSaldo(
                interaction.user.id, self.cliente_id,
                aviso=f"{m('loja_ok')} Carteira ajustada em {'+' if robux > 0 else '−'}{_q(abs(robux))} Robux. Agora: {_q(novo)} Robux.",
                admin=True,
            ))
        try:
            centavos = _ler_reais(bruto.lstrip("-+"))
        except ValueError:
            return await interaction.response.send_message("Digite um valor, ex.: 10,00 ou -5,00.", ephemeral=True)
        if negativo:
            centavos = -centavos
        try:
            novo = await asyncio.to_thread(saldo.ajustar, self.cliente_id, centavos, motivo)
        except EnvioErro as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.edit_message(view=TelaSaldo(
            interaction.user.id, self.cliente_id,
            aviso=f"{m('loja_ok')} Saldo ajustado em {'+' if centavos > 0 else '−'}{_reais(abs(centavos))}. Agora: {_reais(novo)}.",
            admin=True,
        ))


def _tela_deposito(deposito: saldo.Deposito, aviso: str = "") -> tuple[discord.ui.LayoutView, list[discord.File]]:
    view = discord.ui.LayoutView(timeout=None)
    pago = deposito.estado in ("pago", "problema")
    caixa = discord.ui.Container(
        accent_colour=personalizar.cor("saldo" if pago else "aguardando" if deposito.estado == "aguardando" else "cancelado")
    )
    arquivos: list[discord.File] = []
    if pago:
        texto = montar("deposito", deposito.cliente_id, valor=_no_deposito(deposito))
        if deposito.estado == "problema":
            texto += f"\n-# {m('plus_nao')} {deposito.observacao} A loja foi avisada."
        caixa.add_item(discord.ui.TextDisplay(texto))
    elif deposito.estado == "expirado":
        caixa.add_item(discord.ui.TextDisplay(
            f"{m('loja_tempo')} O PIX do depósito **{deposito.id}** venceu. "
            "-# Se você já pagou, fique tranquilo: o bot confere e credita."
        ))
    else:
        if deposito.qr_png:
            galeria = discord.ui.MediaGallery()
            galeria.add_item(media="attachment://deposito.png")
            caixa.add_item(galeria)
            arquivos.append(discord.File(io.BytesIO(deposito.qr_png), filename="deposito.png"))
        taxa = f" + {_reais(deposito.taxa_centavos)} de taxa do PIX" if deposito.taxa_centavos else ""
        linhas = [
            f"{m('loja_dinheiro')} **Depósito {deposito.id}** · {_no_deposito(deposito)} na carteira{taxa}",
            f"{m('loja_pix')} **PIX copia e cola** ({_reais(deposito.total_centavos)})\n```{deposito.copia_e_cola}```",
            f"-# {m('loja_tempo')} Vale até <t:{int(deposito.expira)}:t> (<t:{int(deposito.expira)}:R>). "
            "Quando o pagamento cair, o saldo entra sozinho.",
        ]
        if aviso:
            linhas.insert(0, aviso)
        caixa.add_item(discord.ui.TextDisplay("\n".join(linhas)))
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        linha = discord.ui.ActionRow()
        ja = discord.ui.Button(label="Já paguei", style=discord.ButtonStyle.success, emoji=m("loja_ok"))
        codigo = discord.ui.Button(label="Só o código", style=discord.ButtonStyle.secondary, emoji=m("loja_pix"))
        ja.callback = _botao_ja_depositei(deposito.id)
        codigo.callback = _botao_codigo(deposito.id)
        linha.add_item(ja)
        linha.add_item(codigo)
        caixa.add_item(linha)
    view.add_item(caixa)
    return view, arquivos


def _botao_ja_depositei(deposito_id: str):
    async def acao(interaction: discord.Interaction) -> None:
        deposito = saldo.obter_deposito(deposito_id)
        if deposito is None or deposito.cliente_id != interaction.user.id:
            return await interaction.response.send_message("Depósito não encontrado.", ephemeral=True)
        if deposito.pago_em:
            view, arquivos = _tela_deposito(deposito)
            return await interaction.response.edit_message(view=view, attachments=arquivos)
        import gateways

        falta = deposito.ultima_consulta + gateways.intervalo_consulta() - time.time()
        if falta > 0:
            return await interaction.response.send_message(
                f"{m('loja_tempo')} Já conferi há pouco. Tente de novo em {int(falta) + 1}s "
                "(o bot também confere sozinho).",
                ephemeral=True,
            )
        await interaction.response.defer()
        _telas_deposito[deposito_id] = (interaction, time.time())
        try:
            deposito, pagou = await asyncio.to_thread(saldo.verificar_deposito, deposito_id)
        except EnvioErro as exc:
            return await interaction.followup.send(str(exc), ephemeral=True)
        if pagou:
            await _deposito_pago(deposito)
        else:
            await interaction.followup.send(
                f"{m('loja_tempo')} O pagamento ainda não apareceu. Se já pagou, espere um pouco: "
                "o bot confere sozinho a cada minuto.",
                ephemeral=True,
            )

    return acao


def _botao_codigo(deposito_id: str):
    async def acao(interaction: discord.Interaction) -> None:
        deposito = saldo.obter_deposito(deposito_id)
        if deposito is None or deposito.cliente_id != interaction.user.id:
            return await interaction.response.send_message("Depósito não encontrado.", ephemeral=True)
        await interaction.response.send_message(deposito.copia_e_cola, ephemeral=True)

    return acao


async def _deposito_pago(deposito: saldo.Deposito) -> None:
    import loja_discord

    tela = _telas_deposito.pop(deposito.id, None)
    if tela and time.time() - tela[1] < 14 * 60:
        try:
            view, arquivos = _tela_deposito(deposito)
            await tela[0].edit_original_response(view=view, attachments=arquivos)
        except discord.HTTPException:
            pass
    await avisar_cliente(
        deposito.cliente_id, montar("deposito", deposito.cliente_id, valor=_no_deposito(deposito))
    )
    extra = f" · {m('plus_nao')} {deposito.observacao}" if deposito.observacao else ""
    await loja_discord._avisar_dono(
        f"{m('loja_dinheiro')} Depósito **{deposito.id}** pago · {_no_deposito(deposito)} "
        f"para <@{deposito.cliente_id}> · pagador: {deposito.pagador or '?'}{extra}"
    )


async def vigiar_depositos() -> None:
    """Chamado pela vigia da loja: confere os depósitos pendentes."""
    import gateways

    for deposito in await asyncio.to_thread(saldo.expirar_vencidos):
        tela = _telas_deposito.get(deposito.id)
        if tela and time.time() - tela[1] < 14 * 60:
            try:
                view, arquivos = _tela_deposito(deposito)
                await tela[0].edit_original_response(view=view, attachments=arquivos)
            except discord.HTTPException:
                pass
    if not gateways.configurado():
        return
    for deposito_id in await asyncio.to_thread(saldo.para_vigiar):
        try:
            deposito, pagou = await asyncio.to_thread(saldo.verificar_deposito, deposito_id)
        except EnvioErro as exc:
            log.info("Saldo: consulta do depósito %s falhou: %s", deposito_id, exc)
            continue
        if pagou:
            await _deposito_pago(deposito)
        await asyncio.sleep(1)


async def abrir_saldo(interaction: discord.Interaction) -> None:
    await interaction.response.send_message(view=TelaSaldo(interaction.user.id, interaction.user.id), ephemeral=True)


# ---------------------------------------------------------------- /painel

async def ajustar_market(ativar: bool | None) -> str:
    import config_bot
    dados = None
    if ativar is not False:
        try:
            dados = await asyncio.to_thread(entrega_api.disponibilidade_market)
            if not isinstance(dados, dict) or not dados.get("maxPrice"):
                return "Salve o K no painel SMK antes de ativar. Nenhuma alteração foi feita."
        except entrega_api.ApiErro:
            return ("Não consegui consultar o Market. Confira o K salvo e a chave da API com "
                    "market:read, market:buy, tasks:write e stock:read. Nada foi alterado.")
    if ativar is not None:
        try:
            config_bot.gravar_env("DELIVERY_MARKET_ENABLED", "1" if ativar else "0")
        except OSError:
            return "Não foi possível salvar a configuração da loja."
        entrega_api.esquecer()
        loja.esquecer_estoque()
    if dados is None:
        return "Market desligado. Novas vendas usam só o estoque próprio."
    status = "Market ativado. " if ativar else ""
    return (f"{status}**K salvo:** {_reais(dados['maxPrice'])} por mil\n"
            f"**Próprio:** {_q(dados['ownStock'])} · **Market:** {_q(dados['marketStock'])} "
            f"· **Total com Market:** {_q(dados['stock'])} Robux"
            + ("" if dados.get("online") else "\nAgente offline. Aguarde a conexão para vender."))


SECOES = (
    ("menu", "Menu", "loja_carrinho"),
    ("cores", "Cores", "loja_presente"),
    ("emojis", "Emojis", "loja_robux"),
    ("mensagens", "Mensagens", "loja_sacola"),
    ("cargos", "Cargos", "loja_pessoa"),
    ("saldo", "Saldo", "loja_dinheiro"),
    ("precos", "Preços", "loja_calc"),
    ("cupons", "Cupons", "loja_presente"),
    ("divulgadores", "Divulgadores", "loja_pessoa"),
    ("avisos", "Aviso de compra", "loja_sacola"),
    ("feedback", "Feedback", "loja_ok"),
    ("market", "Market", "loja_carrinho"),
)


class Painel(divulgador_discord.Secoes, discord.ui.LayoutView):
    """Painel do dono. Cada seção redesenha a mesma mensagem."""

    def __init__(self, dono: int, guild: discord.Guild | None, secao: str = "inicio",
                 aviso: str = "", mensagem: str = "pago", pagina: int = 0, alvo: str = "") -> None:
        super().__init__(timeout=1800)
        self.dono, self.guild, self.secao, self.mensagem = dono, guild, secao, mensagem
        self.pagina, self.alvo = pagina, alvo  # página da lista; cupom ou divulgador aberto
        ativa = divulgador_discord.SECAO_MAE.get(secao, secao)
        caixa = discord.ui.Container(accent_colour=personalizar.cor("principal"))
        if aviso:
            caixa.add_item(discord.ui.TextDisplay(aviso))
        getattr(self, f"_secao_{secao}")(caixa)
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        if caixa._total_count + 16 > 40:
            linha = discord.ui.ActionRow()
            linha.add_item(self._botao("Voltar ao painel", "loja_carrinho", discord.ButtonStyle.secondary, self._ir("inicio")))
            caixa.add_item(linha)
            self.add_item(caixa)
            return
        for secoes in (SECOES[:3], SECOES[3:6], SECOES[6:9], SECOES[9:]):
            navegar = discord.ui.ActionRow()
            for chave, rotulo, emoji in secoes:
                botao = discord.ui.Button(
                    label=rotulo, emoji=m(emoji),
                    style=discord.ButtonStyle.primary if chave == ativa else discord.ButtonStyle.secondary,
                )
                botao.callback = self._ir(chave)
                navegar.add_item(botao)
            caixa.add_item(navegar)
        self.add_item(caixa)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.dono:
            await interaction.response.send_message("Esse painel é do dono da loja.", ephemeral=True)
            return False
        return True

    def _novo(self, secao: str | None = None, aviso: str = "", mensagem: str | None = None,
              alvo: str | None = None, pagina: int | None = None) -> "Painel":
        return Painel(
            self.dono, self.guild, secao or self.secao, aviso, mensagem or self.mensagem,
            self.pagina if pagina is None else pagina, self.alvo if alvo is None else alvo,
        )

    def _ir(self, secao: str):
        async def acao(interaction: discord.Interaction) -> None:
            await interaction.response.edit_message(view=self._novo(secao, alvo="", pagina=0))

        return acao

    @staticmethod
    def _botao(rotulo: str, emoji: str, estilo, callback, desligado: bool = False) -> discord.ui.Button:
        botao = discord.ui.Button(label=rotulo, emoji=m(emoji) if emoji else None, style=estilo, disabled=desligado)
        botao.callback = callback
        return botao

    def _secao_market(self, caixa: discord.ui.Container) -> None:
        ativo = entrega_api.market_ativo()
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_carrinho')} Market · {'ativo' if ativo else 'desligado'}\n"
            "Ao ativar, você autoriza compras automáticas com o saldo da conta SMK vinculada. "
            "A loja usa primeiro o estoque próprio e compra só o que faltar para novas vendas.\n"
            "**K máximo:** defina em Market → Comprar → Salvar K no SMK. "
            "O envio pode ter taxa adicional. A compra deve deixar R$ 5,00 para taxas.\n"
            "Envios manuais usam só o estoque próprio."
        ))
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao("Desligar Market" if ativo else "Ativar Market", "loja_carrinho",
                                  discord.ButtonStyle.danger if ativo else discord.ButtonStyle.success,
                                  self._market_acao(not ativo)))
        linha.add_item(self._botao("Consultar estoque", "loja_calc", discord.ButtonStyle.secondary,
                                  self._market_acao(None)))
        linha.add_item(discord.ui.Button(label="Configurar K", url="https://painel.smokingstore.shop/market"))
        caixa.add_item(linha)

    def _market_acao(self, ativar: bool | None):
        async def acao(interaction: discord.Interaction) -> None:
            if not _bot._dono(interaction):
                return await interaction.response.send_message("Só o dono configura o Market.", ephemeral=True)
            await interaction.response.defer()
            aviso = await ajustar_market(ativar)
            await interaction.edit_original_response(view=self._novo("market", aviso=aviso))
        return acao

    # ---------------- início

    def _secao_inicio(self, caixa: discord.ui.Container) -> None:
        total, clientes = saldo.total_em_saldo()
        cargos = ""
        if self.guild is not None:
            dados = personalizar.servidor(self.guild.id)
            comprador = f"<@&{dados['comprador']}>" if dados["comprador"] else "desligado"
            cargos = (
                f"\n- **Cargos neste servidor:** comprador {comprador} · "
                f"{len(dados['faixas'])} faixa(s) de gasto"
            )
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_presente')} Painel da loja\n"
            f"- **Cores:** principal `{personalizar.hex_de(personalizar.cor('principal'))}` · "
            f"entregue `{personalizar.hex_de(personalizar.cor('entregue'))}`\n"
            f"- **Emojis:** loja {personalizar.nome_do_tema('loja')} · envio {personalizar.nome_do_tema('envio')}\n"
            f"- **Mensagens personalizadas:** "
            f"{sum(personalizar.mensagem_mudada(c) for c in personalizar.MENSAGENS_PADRAO)} de {len(personalizar.MENSAGENS_PADRAO)}\n"
            f"- **Saldo:** {_reais(total)} guardados por {clientes} cliente(s) · pagar com saldo "
            f"{'ligado' if personalizar.saldo_opcao('pagar_com_saldo') else 'desligado'}\n"
            f"- **Market:** {'ativo' if entrega_api.market_ativo() else 'desligado'}\n"
            f"- **Feedback:** {'ligado' if feedback.ligado() else 'desligado'}"
            f"{cargos}\n"
            "-# Escolha uma seção nos botões abaixo."
        ))

    # ---------------- menu

    def _secao_menu(self, caixa: discord.ui.Container) -> None:
        import loja_discord

        imagem = personalizar.menu_imagem()
        onde = {"padrao": "banner do bot", "nenhuma": "sem imagem"}.get(imagem, imagem)
        botoes = []
        for chave, padrao in personalizar.BOTOES_MENU.items():
            texto = personalizar.botao_menu(chave)
            botoes.append(f"`{texto}`" if texto else f"~~{padrao}~~ (escondido)")
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_carrinho')} Mensagem do /menu\n"
            f"- **Imagem:** {onde}\n"
            f"- **Botões:** {' · '.join(botoes)} · `Pegar o bot grátis` (fixo)\n"
            f"- **Tópico na compra:** {'ligado' if personalizar.topico_ligado() else 'desligado'} · "
            "quem clica em Comprar num canal ganha um tópico privado com você, e o carrinho, o PIX "
            "e a entrega ficam visíveis ali. Sem mensagem nova por 24 horas, o tópico é apagado "
            "(pedido com PIX ou entrega em andamento não é)\n"
            "-# O texto, a imagem e os botões mudam como quiser. O botão **Pegar o bot grátis** e o link "
            "do GitHub no fim são fixos."
        ))
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        caixa.add_item(discord.ui.TextDisplay(loja_discord.legenda_menu()[:1500]))
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao("Editar texto", "loja_calc", discord.ButtonStyle.primary, self._menu_texto))
        linha.add_item(self._botao("Botões", "loja_mais", discord.ButtonStyle.primary, self._menu_botoes))
        linha.add_item(self._botao("Imagem", "loja_presente", discord.ButtonStyle.primary, self._menu_imagem))
        linha.add_item(self._botao("Prévia", "loja_ok", discord.ButtonStyle.secondary, self._menu_previa))
        linha.add_item(self._botao("Voltar ao padrão", "loja_lixo", discord.ButtonStyle.danger, self._menu_padrao))
        caixa.add_item(linha)
        linha2 = discord.ui.ActionRow()
        linha2.add_item(self._botao(
            "Desligar tópico na compra" if personalizar.topico_ligado() else "Ligar tópico na compra",
            "plus_fila", discord.ButtonStyle.secondary, self._alternar_topico,
        ))
        caixa.add_item(linha2)

    async def _alternar_topico(self, interaction: discord.Interaction) -> None:
        personalizar.mudar_topico(not personalizar.topico_ligado())
        await interaction.response.edit_message(view=self._novo())

    async def _menu_texto(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalMensagem(self, "menu"))

    async def _menu_botoes(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalBotoesMenu(self))

    async def _menu_imagem(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalImagemMenu(self))

    async def _menu_previa(self, interaction: discord.Interaction) -> None:
        import loja_discord

        await interaction.response.defer(ephemeral=True, thinking=True)
        await interaction.followup.send(ephemeral=True, **await loja_discord.conteudo_menu())

    async def _menu_padrao(self, interaction: discord.Interaction) -> None:
        personalizar.menu_padrao()
        await interaction.response.edit_message(view=self._novo(aviso=f"{m('loja_ok')} /menu de volta ao padrão."))

    # ---------------- preços

    def _secao_precos(self, caixa: discord.ui.Container) -> None:
        tabela = precos.carregar()
        linhas = [f"## {m('loja_calc')} Preços · modo **{'preço fixo' if tabela.modo == 'fixo' else 'por faixas'}**"]
        for faixa, k in precos.resumo_tabela(tabela):
            linhas.append(f"- {faixa}: **R$ {precos.k_texto(k)}** por 1.000 Robux")
        exemplos = " · ".join(
            f"{_q(r)} = {precos.reais(precos.preco(r, tabela))}" for r in (tabela.faixa1, tabela.faixa2, tabela.faixa3)
        )
        linhas.append(f"- Menu mostra: **R$ {precos.k_texto(tabela.k_anuncio)}** · taxa do PIX: **{precos.texto_taxa(tabela)}**")
        linhas.append(
            f"-# Exemplos (sem a taxa): {exemplos} · mínimo {tabela.minimo_robux} Robux / {precos.reais(tabela.minimo_reais)}"
        )
        caixa.add_item(discord.ui.TextDisplay("\n".join(linhas)))
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao("Valores do K", "loja_calc", discord.ButtonStyle.primary, self._precos_k))
        linha.add_item(self._botao("Faixas e mínimos", "loja_mais", discord.ButtonStyle.primary, self._precos_faixas))
        linha.add_item(self._botao(
            "Usar faixas" if tabela.modo == "fixo" else "Usar preço fixo", "plus_fila",
            discord.ButtonStyle.secondary, self._precos_modo,
        ))
        caixa.add_item(linha)
        taxa = discord.ui.ActionRow()
        for modo, rotulo in (("percentual", "Taxa em %"), ("fixo", "Taxa fixa"), ("misto", "Taxa mista")):
            taxa.add_item(self._botao(
                rotulo, "loja_pix",
                discord.ButtonStyle.primary if tabela.taxa_pix_modo == modo else discord.ButtonStyle.secondary,
                self._taxa_modo(modo),
            ))
        taxa.add_item(self._botao("Valor da taxa", "loja_dinheiro", discord.ButtonStyle.secondary, self._taxa_valor))
        caixa.add_item(taxa)

    async def _precos_k(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalPrecosK(self))

    async def _precos_faixas(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalPrecosFaixas(self))

    async def _taxa_valor(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalTaxa(self))

    async def _precos_modo(self, interaction: discord.Interaction) -> None:
        novo = "faixas" if precos.carregar().modo == "fixo" else "fixo"
        await interaction.response.edit_message(view=self._novo(aviso=_salvar_precos(modo=novo)))

    def _taxa_modo(self, modo: str):
        async def acao(interaction: discord.Interaction) -> None:
            await interaction.response.edit_message(view=self._novo(aviso=_salvar_precos(taxa_pix_modo=modo)))

        return acao

    # ---------------- aviso de compra

    def _secao_avisos(self, caixa: discord.ui.Container) -> None:
        import loja_discord

        dados = loja_discord._ler_aviso()
        canal = int(dados.get("canal_id") or 0)
        legenda = personalizar.mensagem("compra_publica") if personalizar.mensagem_mudada("compra_publica") else (
            (dados.get("mensagem") or "").strip() or loja_discord._AVISO_PADRAO
        )
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_sacola')} Aviso de compra\n"
            f"- **Canal:** {f'<#{canal}>' if canal else 'desligado (escolha um canal para ligar)'}\n"
            "- Cada compra entregue vira um cartão com a foto, a quantia e o valor, e um botão "
            "**Comprar Robux** que leva a pessoa ao menu.\n"
            f"- **Legenda:** {legenda[:600]}\n"
            "-# Variáveis da legenda: {cliente} {nome} {robux} {valor} {pedido} {contas}"
        ))
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        seletor = discord.ui.ChannelSelect(
            placeholder="Canal do aviso de compra", min_values=0, max_values=1,
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            default_values=[discord.Object(id=canal, type=discord.abc.GuildChannel)] if canal else [],
        )

        async def escolher(interaction: discord.Interaction) -> None:
            escolhido = seletor.values[0] if seletor.values else None
            loja_discord._gravar_aviso(escolhido.id if escolhido else None, None, None if escolhido else False)
            aviso = f"{m('loja_ok')} Aviso de compra em {f'<#{escolhido.id}>' if escolhido else 'nenhum canal (desligado)'}."
            await interaction.response.edit_message(view=self._novo(aviso=aviso))

        seletor.callback = escolher
        linha0 = discord.ui.ActionRow()
        linha0.add_item(seletor)
        caixa.add_item(linha0)
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao("Editar legenda", "loja_calc", discord.ButtonStyle.primary, self._avisos_legenda))
        linha.add_item(self._botao("Desligar aviso", "loja_lixo", discord.ButtonStyle.danger, self._avisos_desligar, not canal))
        caixa.add_item(linha)

    async def _avisos_legenda(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalMensagem(self, "compra_publica"))

    async def _avisos_desligar(self, interaction: discord.Interaction) -> None:
        import loja_discord

        loja_discord._gravar_aviso(None, None, False)
        await interaction.response.edit_message(view=self._novo(aviso=f"{m('loja_ok')} Aviso de compra desligado."))

    # ---------------- feedback

    def _secao_feedback(self, caixa: discord.ui.Container) -> None:
        total, media = feedback.resumo()
        canal = feedback.canal_id()
        onde = f"<#{canal}>" if canal else "DM dos donos (nenhum canal escolhido)"
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_ok')} Feedback das compras\n"
            f"- **Pedir avaliação:** {'ligado' if feedback.ligado() else 'desligado'} · quando um pedido "
            "comprado no servidor é entregue, o cliente recebe na DM uma nota de 1 a 5 estrelas e um "
            "formulário (entrega e servidor). Uma vez por pedido.\n"
            f"- **Respostas vão para:** {onde}\n"
            f"- **Avaliações recebidas:** {total}" + (f" · média {media:.1f} de 5".replace(".", ",") if total else "") + "\n"
            "-# Se o cliente fechou a DM, não há como avisar e o pedido fica sem avaliação."
        ))
        caixa.add_item(discord.ui.Separator(spacing=PEQUENO))
        seletor = discord.ui.ChannelSelect(
            placeholder="Canal das avaliações", min_values=0, max_values=1,
            channel_types=[discord.ChannelType.text, discord.ChannelType.news],
            default_values=[discord.Object(id=canal, type=discord.abc.GuildChannel)] if canal else [],
        )

        async def escolher(interaction: discord.Interaction) -> None:
            escolhido = seletor.values[0] if seletor.values else None
            feedback.mudar_canal(escolhido.id if escolhido else 0)
            aviso = f"{m('loja_ok')} Avaliações em {f'<#{escolhido.id}>' if escolhido else 'DM dos donos'}."
            await interaction.response.edit_message(view=self._novo(aviso=aviso))

        seletor.callback = escolher
        linha0 = discord.ui.ActionRow()
        linha0.add_item(seletor)
        caixa.add_item(linha0)
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao(
            "Desligar avaliações" if feedback.ligado() else "Ligar avaliações", "plus_fila",
            discord.ButtonStyle.secondary, self._alternar_feedback,
        ))
        linha.add_item(self._botao("Editar texto", "loja_calc", discord.ButtonStyle.primary, self._feedback_texto))
        linha.add_item(self._botao("Prévia", "loja_ok", discord.ButtonStyle.secondary, self._feedback_previa))
        caixa.add_item(linha)

    async def _alternar_feedback(self, interaction: discord.Interaction) -> None:
        feedback.mudar_ligado(not feedback.ligado())
        await interaction.response.edit_message(view=self._novo())

    async def _feedback_texto(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalFeedbackTexto(self))

    async def _feedback_previa(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(view=feedback._tela_previa(), ephemeral=True)

    # ---------------- cores

    def _secao_cores(self, caixa: discord.ui.Container) -> None:
        linhas = [f"## {m('loja_presente')} Cores do bot"]
        for chave, nome in personalizar.NOMES_CORES.items():
            linhas.append(f"- {nome}: `{personalizar.hex_de(personalizar.cor(chave))}`")
        linhas.append(
            "-# Principal pinta a barra lateral e as imagens (menu, carrinho, PIX, compra e envio). "
            "As outras cores valem para os avisos. Use código hex, ex.: #FF0055."
        )
        caixa.add_item(discord.ui.TextDisplay("\n".join(linhas)))
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao("Cores da loja", "loja_calc", discord.ButtonStyle.primary, self._modal_cores("loja")))
        linha.add_item(self._botao("Cores dos pedidos", "loja_sacola", discord.ButtonStyle.primary, self._modal_cores("pedidos")))
        linha.add_item(self._botao("Voltar ao padrão", "loja_lixo", discord.ButtonStyle.danger, self._cores_padrao))
        caixa.add_item(linha)

    def _modal_cores(self, grupo: str):
        chaves = ("principal", "carrinho", "aguardando", "saldo") if grupo == "loja" else (
            "entregando", "entregue", "problema", "cancelado")

        async def acao(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(ModalCores(self, chaves))

        return acao

    async def _cores_padrao(self, interaction: discord.Interaction) -> None:
        personalizar.cores_padrao()
        await interaction.response.edit_message(view=self._novo(aviso=f"{m('loja_ok')} Cores de volta ao padrão."))

    # ---------------- emojis

    def _secao_emojis(self, caixa: discord.ui.Container) -> None:
        loja_ = " ".join(m(n) for n in ("loja_carrinho", "loja_pix", "loja_robux", "loja_ok", "loja_presente", "loja_dinheiro"))
        envio = " ".join(m(n) for n in ("plus_envio", "plus_robux", "plus_ok", "plus_fila", "plus_raio"))
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_robux')} Cor dos emojis\n"
            f"- **Loja** ({personalizar.nome_do_tema('loja')}): {loja_}\n"
            f"- **Envio** ({personalizar.nome_do_tema('envio')}): {envio}\n"
            "-# Ao trocar, o bot redesenha os emojis e publica de novo no Discord (leva alguns segundos). "
            "Mensagens antigas da loja podem ficar sem o emoji: mande o /menu de novo."
        ))
        for grupo, rotulo in (("loja", "Tema dos emojis da loja"), ("envio", "Tema dos emojis do envio")):
            atual = personalizar.tema(grupo)
            opcoes = [
                discord.SelectOption(label=dados["nome"][:100], value=nome, default=nome == atual,
                                     description=" → ".join(dados["paradas"])[:100])
                for nome, dados in personalizar.TEMAS.items()
            ]
            if atual == "custom":
                opcoes.append(discord.SelectOption(label="Personalizado", value="custom", default=True))
            seletor = discord.ui.Select(placeholder=rotulo, options=opcoes[:25])
            seletor.callback = self._trocar_tema(grupo, seletor)
            linha = discord.ui.ActionRow()
            linha.add_item(seletor)
            caixa.add_item(linha)
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao("Cores próprias (loja)", "loja_calc", discord.ButtonStyle.primary, self._modal_tema("loja")))
        linha.add_item(self._botao("Cores próprias (envio)", "plus_raio", discord.ButtonStyle.primary, self._modal_tema("envio")))
        caixa.add_item(linha)

    def _trocar_tema(self, grupo: str, seletor: discord.ui.Select):
        async def acao(interaction: discord.Interaction) -> None:
            try:
                personalizar.mudar_tema(grupo, seletor.values[0])
            except ValueError as exc:
                return await interaction.response.send_message(str(exc), ephemeral=True)
            await self.publicar_emojis(interaction)

        return acao

    def _modal_tema(self, grupo: str):
        async def acao(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(ModalTema(self, grupo))

        return acao

    async def publicar_emojis(self, interaction: discord.Interaction) -> None:
        # Não reenvia o painel agora: um emoji apagado na tentativa anterior deixa o
        # id inválido e o Discord recusa a mensagem inteira (Invalid emoji).
        if not interaction.response.is_done():
            await interaction.response.defer()
        await _bot._carregar_emojis()
        aviso = f"{m('loja_ok')} Emojis atualizados."
        try:
            await interaction.edit_original_response(view=self._novo(aviso=aviso))
        except discord.HTTPException as exc:
            if getattr(exc, "code", None) != 50035:
                raise
            _bot.EMOJI.update(_bot.RESERVA)
            await interaction.edit_original_response(
                view=self._novo(aviso=f"{m('loja_tempo')} Não publiquei os emojis novos. O painel segue com os emojis padrão.")
            )

    # ---------------- mensagens

    def _secao_mensagens(self, caixa: discord.ui.Container) -> None:
        chave = self.mensagem
        atual = personalizar.mensagem(chave)
        mudada = personalizar.mensagem_mudada(chave)
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_sacola')} Mensagens\n"
            f"**{personalizar.NOMES_MENSAGENS[chave]}** {'(personalizada)' if mudada else '(padrão)'}\n"
            f"```{atual[:1500]}```"
        ))
        seletor = discord.ui.Select(
            placeholder="Escolha a mensagem",
            options=[
                discord.SelectOption(
                    label=nome[:100], value=c, default=c == chave,
                    description=("personalizada" if personalizar.mensagem_mudada(c) else "padrão"),
                )
                for c, nome in personalizar.NOMES_MENSAGENS.items()
            ],
        )

        async def escolher(interaction: discord.Interaction) -> None:
            await interaction.response.edit_message(view=self._novo(mensagem=seletor.values[0]))

        seletor.callback = escolher
        linha_sel = discord.ui.ActionRow()
        linha_sel.add_item(seletor)
        caixa.add_item(linha_sel)
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao("Editar", "loja_calc", discord.ButtonStyle.primary, self._editar_mensagem))
        linha.add_item(self._botao("Prévia", "loja_ok", discord.ButtonStyle.secondary, self._previa))
        linha.add_item(self._botao("Variáveis", "loja_sacola", discord.ButtonStyle.secondary, self._variaveis))
        linha.add_item(self._botao("Voltar ao padrão", "loja_lixo", discord.ButtonStyle.danger,
                                   self._mensagem_padrao, desligado=not mudada))
        caixa.add_item(linha)

    async def _editar_mensagem(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalMensagem(self, self.mensagem))

    async def _previa(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_message(
            f"-# Prévia de **{personalizar.NOMES_MENSAGENS[self.mensagem]}** com dados de exemplo:\n"
            + _exemplo(self.mensagem, interaction),
            ephemeral=True,
        )

    async def _variaveis(self, interaction: discord.Interaction) -> None:
        linhas = [f"`{v}` {d}" for v, d in personalizar.VARIAVEIS.items()]
        await interaction.response.send_message(
            "**Variáveis das mensagens**\n" + "\n".join(linhas)
            + "\n-# Também vale Markdown do Discord: **negrito**, *itálico*, -# texto pequeno, > citação.",
            ephemeral=True,
        )

    async def _mensagem_padrao(self, interaction: discord.Interaction) -> None:
        personalizar.mudar_mensagem(self.mensagem, None)
        await interaction.response.edit_message(view=self._novo(aviso=f"{m('loja_ok')} Mensagem de volta ao padrão."))

    # ---------------- cargos

    def _secao_cargos(self, caixa: discord.ui.Container) -> None:
        if self.guild is None:
            caixa.add_item(discord.ui.TextDisplay(
                f"## {m('loja_pessoa')} Cargos\nUse o /painel **dentro do servidor** para configurar os cargos dele."
            ))
            return
        dados = personalizar.servidor(self.guild.id)
        linhas = [f"## {m('loja_pessoa')} Cargos em {self.guild.name}"]
        comprador = self.guild.get_role(dados["comprador"]) if dados["comprador"] else None
        linhas.append(f"- **Comprador** (1ª compra entregue): {comprador.mention if comprador else 'desligado'}")
        if dados["faixas"]:
            linhas.append("- **Por valor gasto:**")
            for minimo, cargo_id in dados["faixas"]:
                cargo = self.guild.get_role(cargo_id)
                linhas.append(f"  - a partir de **{_reais(minimo)}** → {cargo.mention if cargo else '(cargo apagado)'}")
        else:
            linhas.append("- **Por valor gasto:** nenhuma faixa. Escolha um cargo abaixo para criar.")
        linhas.append(
            f"- **Modo:** {'só o cargo da maior faixa (troca ao subir)' if dados['so_maior'] else 'acumula todos os cargos alcançados'}"
        )
        problemas = []
        for cargo_id in [dados["comprador"], *[c for _m, c in dados["faixas"]]]:
            cargo = self.guild.get_role(cargo_id) if cargo_id else None
            if cargo is not None:
                motivo = _checar_cargo(self.guild, cargo)
                if motivo and motivo not in problemas:
                    problemas.append(motivo)
        for motivo in problemas:
            linhas.append(f"{m('plus_nao')} {motivo}")
        caixa.add_item(discord.ui.TextDisplay("\n".join(linhas)))

        sel_comprador = discord.ui.RoleSelect(
            placeholder="Cargo de comprador", min_values=0, max_values=1,
            default_values=[discord.Object(id=comprador.id, type=discord.Role)] if comprador else [],
        )

        async def mudar_comprador(interaction: discord.Interaction) -> None:
            cargo = sel_comprador.values[0] if sel_comprador.values else None
            personalizar.mudar_comprador(self.guild.id, cargo.id if cargo else 0)
            aviso = f"{m('loja_ok')} Cargo de comprador: {cargo.mention if cargo else 'desligado'}."
            await interaction.response.edit_message(view=self._novo(aviso=aviso))

        sel_comprador.callback = mudar_comprador
        linha1 = discord.ui.ActionRow()
        linha1.add_item(sel_comprador)
        caixa.add_item(linha1)

        sel_faixa = discord.ui.RoleSelect(placeholder="Adicionar faixa de gasto: escolha o cargo", min_values=1, max_values=1)

        async def nova_faixa(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(ModalFaixa(self, sel_faixa.values[0]))

        sel_faixa.callback = nova_faixa
        linha2 = discord.ui.ActionRow()
        linha2.add_item(sel_faixa)
        caixa.add_item(linha2)

        if dados["faixas"]:
            remover = discord.ui.Select(
                placeholder="Remover uma faixa",
                options=[
                    discord.SelectOption(
                        label=f"{_reais(minimo)} → {getattr(self.guild.get_role(cargo_id), 'name', 'cargo apagado')}"[:100],
                        value=str(cargo_id),
                    )
                    for minimo, cargo_id in dados["faixas"]
                ][:25],
            )

            async def tirar(interaction: discord.Interaction) -> None:
                personalizar.remover_faixa(self.guild.id, int(remover.values[0]))
                await interaction.response.edit_message(view=self._novo(aviso=f"{m('loja_lixo')} Faixa removida."))

            remover.callback = tirar
            linha3 = discord.ui.ActionRow()
            linha3.add_item(remover)
            caixa.add_item(linha3)

        linha4 = discord.ui.ActionRow()
        linha4.add_item(self._botao(
            "Acumular cargos" if dados["so_maior"] else "Só o maior cargo", "plus_fila",
            discord.ButtonStyle.secondary, self._alternar_modo,
        ))
        linha4.add_item(self._botao("Dar cargos a quem já comprou", "loja_presente", discord.ButtonStyle.success, self._sincronizar))
        caixa.add_item(linha4)

    async def _alternar_modo(self, interaction: discord.Interaction) -> None:
        atual = personalizar.servidor(self.guild.id)["so_maior"]
        personalizar.mudar_so_maior(self.guild.id, not atual)
        await interaction.response.edit_message(view=self._novo())

    async def _sincronizar(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(
            view=self._novo(aviso=f"{m('loja_tempo')} Dando os cargos a quem já comprou... (pode levar um pouco)")
        )
        vistos, aqui = await sincronizar_cargos(self.guild)
        await interaction.edit_original_response(view=self._novo(
            aviso=f"{m('loja_ok')} Conferi {vistos} comprador(es); {aqui} estão neste servidor e receberam os cargos."
        ))

    # ---------------- saldo

    def _secao_saldo(self, caixa: discord.ui.Container) -> None:
        total, clientes = saldo.total_em_saldo()
        robux, com_robux = saldo.total_robux()
        pagar = personalizar.saldo_opcao("pagar_com_saldo")
        minimo = int(personalizar.saldo_opcao("deposito_minimo"))
        maximo = int(personalizar.saldo_opcao("deposito_maximo"))
        caixa.add_item(discord.ui.TextDisplay(
            f"## {m('loja_dinheiro')} Carteira dos clientes\n"
            f"- **Guardado em Robux:** {_q(robux)} Robux ({com_robux} cliente(s))\n"
            f"- **Guardado em reais:** {_reais(total)} ({clientes} cliente(s))\n"
            f"- **Usar a carteira no carrinho:** {'ligado' if pagar else 'desligado'} · sem PIX e sem taxa do PIX\n"
            "- **Entrega recusada pela Roblox** (ex.: conta no limite): o que faltava vai sozinho para a "
            "carteira do cliente em Robux, e ele usa em outro @username\n"
            f"- **Depósito em reais:** de {_reais(minimo)} até {_reais(maximo)} · **em Robux:** pela tabela de "
            "preços, até o estoque disponível (taxa do PIX à parte)\n"
            "-# O cliente usa /saldo ou o botão **Saldo** do /menu. Você vê e ajusta a de qualquer um com "
            "/saldo usuario:@pessoa (ajuste em reais, robux em Robux)."
        ))
        linha = discord.ui.ActionRow()
        linha.add_item(self._botao(
            "Desligar carteira no carrinho" if pagar else "Ligar carteira no carrinho", "loja_carrinho",
            discord.ButtonStyle.secondary, self._alternar("pagar_com_saldo"),
        ))
        linha.add_item(self._botao("Limites do depósito", "loja_calc", discord.ButtonStyle.primary, self._limites))
        caixa.add_item(linha)

    def _alternar(self, opcao: str):
        async def acao(interaction: discord.Interaction) -> None:
            personalizar.mudar_saldo_opcao(opcao, not personalizar.saldo_opcao(opcao))
            await interaction.response.edit_message(view=self._novo())

        return acao

    async def _limites(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalLimites(self))


class ModalCores(discord.ui.Modal, title="Cores (código hex)"):
    def __init__(self, painel: Painel, chaves: tuple[str, ...]) -> None:
        super().__init__()
        self.painel, self.chaves = painel, chaves
        self.campos = {}
        for chave in chaves:
            campo = discord.ui.TextInput(
                placeholder="#8B5CF6 (vazio = padrão)", default=personalizar.hex_de(personalizar.cor(chave)),
                max_length=7, required=False,
            )
            self.campos[chave] = campo
            self.add_item(discord.ui.Label(text=personalizar.NOMES_CORES[chave][:45], component=campo))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            personalizar.mudar_cores({c: str(campo.value or "") for c, campo in self.campos.items()})
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.edit_message(view=self.painel._novo(aviso=f"{m('loja_ok')} Cores salvas."))


class ModalTema(discord.ui.Modal, title="Cores próprias dos emojis"):
    def __init__(self, painel: Painel, grupo: str) -> None:
        super().__init__(title=f"Emojis da {'loja' if grupo == 'loja' else 'parte de envio'}")
        self.painel, self.grupo = painel, grupo
        paradas, _brilho = personalizar.degrade(grupo)
        self.campos = []
        for rotulo, (_p, rgb) in zip(("Cor do início", "Cor do meio", "Cor do fim"), paradas):
            campo = discord.ui.TextInput(default="#%02X%02X%02X" % rgb, max_length=7)
            self.campos.append(campo)
            self.add_item(discord.ui.Label(text=rotulo, component=campo))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            personalizar.tema_personalizado(self.grupo, *(str(c.value) for c in self.campos))
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await self.painel.publicar_emojis(interaction)


class ModalMensagem(discord.ui.Modal, title="Editar mensagem"):
    def __init__(self, painel: Painel, chave: str) -> None:
        super().__init__(title=personalizar.NOMES_MENSAGENS[chave][:45])
        self.painel, self.chave = painel, chave
        self.campo = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, default=personalizar.mensagem(chave)[:1800], max_length=1800,
        )
        self.add_item(discord.ui.Label(
            text="Texto", description="Variáveis: {cliente} {robux} {valor} {pedido} {contas} {saldo}... e {e:loja_ok}",
            component=self.campo,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        personalizar.mudar_mensagem(self.chave, str(self.campo.value or ""))
        await interaction.response.edit_message(view=self.painel._novo(
            aviso=f"{m('loja_ok')} Mensagem salva. Use **Prévia** para ver como fica."
        ))


def _numero(texto: str) -> float | None:
    texto = str(texto or "").strip().replace("R$", "").replace(" ", "").replace(",", ".")
    return float(texto) if texto else None


def _salvar_precos(**mudancas) -> str:
    """Salva e devolve o aviso para o painel. Campo vazio não muda nada."""
    try:
        tabela = precos.atualizar(**mudancas)
    except (ValueError, TypeError) as exc:
        return f"{m('plus_nao')} Não salvei: {exc}"
    return f"{m('loja_ok')} Preços salvos · {precos.texto_taxa(tabela)} de taxa do PIX."


class _ModalPrecos(discord.ui.Modal):
    CAMPOS: tuple = ()

    def __init__(self, painel: "Painel") -> None:
        super().__init__()
        self.painel = painel
        self.entradas: dict[str, discord.ui.TextInput] = {}
        tabela = precos.carregar()
        for chave, rotulo, descricao in self.CAMPOS:
            atual = getattr(tabela, chave, tabela.k_fixo)
            entrada = discord.ui.TextInput(required=False, max_length=12, placeholder=f"atual: {atual}")
            self.entradas[chave] = entrada
            self.add_item(discord.ui.Label(text=rotulo, description=descricao, component=entrada))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            mudancas = {}
            for chave, entrada in self.entradas.items():
                valor = _numero(str(entrada.value))
                if valor is not None:
                    mudancas[chave] = valor
        except ValueError:
            return await interaction.response.send_message("Digite só números, ex.: 45 ou 0,45.", ephemeral=True)
        if not mudancas:
            return await interaction.response.send_message("Nada para mudar: todos os campos estavam vazios.", ephemeral=True)
        for chave in ("faixa1", "faixa2", "faixa3", "minimo_robux"):
            if chave in mudancas:
                mudancas[chave] = int(mudancas[chave])
        await interaction.response.edit_message(view=self.painel._novo(aviso=_salvar_precos(**mudancas)))


class ModalPrecosK(_ModalPrecos, title="Valores do K (R$ por 1.000)"):
    CAMPOS = (
        ("preco", "K fixo (liga o preço fixo)", "Vale para qualquer quantidade"),
        ("k100", "K da menor faixa (liga as faixas)", ""),
        ("k500", "K da faixa do meio", ""),
        ("k1000", "K da maior faixa", "E de tudo que passar dela"),
        ("k_anuncio", "K mostrado no menu", ""),
    )

    def __init__(self, painel: "Painel") -> None:
        # "preco" não é campo da tabela: mostra o K fixo de hoje
        super().__init__(painel)
        self.entradas["preco"].placeholder = f"atual: {precos.carregar().k_fixo}"


class ModalPrecosFaixas(_ModalPrecos, title="Faixas e mínimos"):
    CAMPOS = (
        ("faixa1", "Menor quantidade (Robux)", ""),
        ("faixa2", "Quantidade do meio (Robux)", ""),
        ("faixa3", "Maior quantidade (Robux)", "Dela para cima o K não muda"),
        ("minimo_robux", "Mínimo de Robux por conta", "10 ou mais"),
        ("minimo_reais", "Valor mínimo do pedido (R$)", "R$ 0,50 ou mais"),
    )


class ModalTaxa(_ModalPrecos, title="Taxa do PIX"):
    CAMPOS = (
        ("taxa_pix", "Taxa fixa (R$)", "Usada nos modos fixo e misto"),
        ("taxa_pix_pct", "Taxa em % do pedido", "Usada nos modos % e misto"),
    )


class ModalFeedbackTexto(discord.ui.Modal, title="Texto do pedido de avaliação"):
    def __init__(self, painel: Painel) -> None:
        super().__init__()
        self.painel = painel
        self.campo = discord.ui.TextInput(
            style=discord.TextStyle.paragraph, default=feedback.texto()[:1800], max_length=1800,
        )
        self.add_item(discord.ui.Label(
            text="Texto da DM", description=f"Variáveis: {feedback.VARIAVEIS}. Vazio volta ao padrão.",
            component=self.campo,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        texto = str(self.campo.value or "").strip()
        feedback.mudar_texto("" if texto == feedback.TEXTO_PADRAO else texto)
        await interaction.response.edit_message(view=self.painel._novo(
            aviso=f"{m('loja_ok')} Texto salvo. Use **Prévia** para ver como fica."
        ))


class ModalBotoesMenu(discord.ui.Modal, title="Botões do /menu"):
    def __init__(self, painel: Painel) -> None:
        super().__init__()
        self.painel = painel
        self.campos = {}
        for chave, padrao in personalizar.BOTOES_MENU.items():
            campo = discord.ui.TextInput(
                default=personalizar.botao_menu(chave), placeholder=padrao, max_length=80,
                required=chave == "comprar",
            )
            self.campos[chave] = campo
            dica = "Obrigatório" if chave == "comprar" else "Vazio esconde o botão"
            self.add_item(discord.ui.Label(text=f"Botão {padrao}"[:45], description=dica, component=campo))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        personalizar.mudar_botoes_menu({c: str(campo.value or "") for c, campo in self.campos.items()})
        await interaction.response.edit_message(view=self.painel._novo(
            aviso=f"{m('loja_ok')} Botões salvos. Os novos /menu já saem assim."
        ))


class ModalImagemMenu(discord.ui.Modal, title="Imagem do /menu"):
    def __init__(self, painel: Painel) -> None:
        super().__init__()
        self.painel = painel
        self.campo = discord.ui.TextInput(default=personalizar.menu_imagem(), max_length=500)
        self.add_item(discord.ui.Label(
            text="Link da imagem",
            description="Link https (png, jpg ou gif), 'padrao' para o banner do bot ou 'nenhuma'",
            component=self.campo,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            personalizar.mudar_menu_imagem(str(self.campo.value or ""))
        except ValueError as exc:
            return await interaction.response.send_message(str(exc), ephemeral=True)
        await interaction.response.edit_message(view=self.painel._novo(aviso=f"{m('loja_ok')} Imagem salva."))


class ModalFaixa(discord.ui.Modal, title="Faixa de gasto"):
    valor = discord.ui.Label(
        text="Gasto mínimo para ganhar o cargo (R$)",
        description="Soma dos pedidos entregues do cliente",
        component=discord.ui.TextInput(placeholder="ex.: 100,00", max_length=12),
    )

    def __init__(self, painel: Painel, cargo: discord.Role) -> None:
        super().__init__(title=f"Cargo {cargo.name}"[:45])
        self.painel, self.cargo = painel, cargo

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            centavos = _ler_reais(str(self.valor.component.value))
            personalizar.adicionar_faixa(self.painel.guild.id, centavos, self.cargo.id)
        except ValueError as exc:
            return await interaction.response.send_message(str(exc) or "Digite um valor, ex.: 100,00.", ephemeral=True)
        motivo = _checar_cargo(self.painel.guild, self.cargo)
        aviso = f"{m('loja_ok')} {self.cargo.mention} a partir de {_reais(centavos)} gastos."
        if motivo:
            aviso += f"\n{m('plus_nao')} Atenção: {motivo}"
        await interaction.response.edit_message(view=self.painel._novo(aviso=aviso))


class ModalLimites(discord.ui.Modal, title="Limites do depósito"):
    def __init__(self, painel: Painel) -> None:
        super().__init__()
        self.painel = painel
        self.minimo = discord.ui.TextInput(
            default=f"{int(personalizar.saldo_opcao('deposito_minimo')) / 100:.2f}".replace(".", ","), max_length=10
        )
        self.maximo = discord.ui.TextInput(
            default=f"{int(personalizar.saldo_opcao('deposito_maximo')) / 100:.2f}".replace(".", ","), max_length=10
        )
        self.add_item(discord.ui.Label(text="Depósito mínimo (R$)", component=self.minimo))
        self.add_item(discord.ui.Label(text="Depósito máximo (R$)", component=self.maximo))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            minimo = _ler_reais(str(self.minimo.value))
            maximo = _ler_reais(str(self.maximo.value))
        except ValueError:
            return await interaction.response.send_message("Digite valores, ex.: 1,00 e 5000,00.", ephemeral=True)
        if minimo < 100 or maximo < minimo:
            return await interaction.response.send_message(
                "O mínimo precisa ser pelo menos R$ 1,00 e o máximo maior que o mínimo.", ephemeral=True
            )
        personalizar.mudar_saldo_opcao("deposito_minimo", minimo)
        personalizar.mudar_saldo_opcao("deposito_maximo", maximo)
        await interaction.response.edit_message(view=self.painel._novo(aviso=f"{m('loja_ok')} Limites salvos."))


# ---------------------------------------------------------------- comandos


def registrar(client: discord.Client, bot_modulo) -> None:
    global _client, _bot
    _client, _bot = client, bot_modulo
    arvore = client.tree
    todos = dict(guilds=True, dms=True, private_channels=True)

    @arvore.command(name="painel", description="(Dono) Personalize a loja: cores, emojis, mensagens, saldo e cargos")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    async def painel(interaction: discord.Interaction) -> None:
        if not _bot._dono(interaction):
            return await interaction.response.send_message("Só o dono da loja pode usar.", ephemeral=True)
        guild = interaction.guild if interaction.guild and _client.get_guild(interaction.guild.id) else None
        await interaction.response.send_message(view=Painel(interaction.user.id, guild), ephemeral=True)

    @arvore.command(name="comissao", description="(Divulgador) Seus cupons, vendas, comissão e saque")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    async def comissao(interaction: discord.Interaction) -> None:
        await divulgador_discord.abrir(interaction)

    @arvore.command(name="saldo", description="Seu saldo na loja: ver, depositar por PIX e usar nas compras")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(**todos)
    @app_commands.describe(
        usuario="(Dono) Ver o saldo de outra pessoa",
        ajuste="(Dono) Somar ao saldo dela, em reais. Negativo tira",
        robux="(Dono) Somar Robux à carteira dela. Negativo tira",
        motivo="(Dono) Motivo do ajuste, aparece no extrato",
    )
    async def saldo_cmd(
        interaction: discord.Interaction,
        usuario: discord.User | None = None,
        ajuste: app_commands.Range[float, -100000.0, 100000.0] | None = None,
        robux: app_commands.Range[int, -1000000, 1000000] | None = None,
        motivo: app_commands.Range[str, 1, 100] | None = None,
    ) -> None:
        dono = _bot._dono(interaction)
        if (usuario is not None or ajuste is not None or robux is not None) and not dono:
            return await interaction.response.send_message(
                "Só o dono da loja vê ou ajusta o saldo de outra pessoa.", ephemeral=True
            )
        alvo = usuario.id if usuario is not None else interaction.user.id
        aviso = ""
        if ajuste is not None and robux is not None:
            return await interaction.response.send_message("Ajuste uma moeda por vez para conferir o novo saldo.",ephemeral=True)
        if ajuste is not None:
            centavos = round(ajuste * 100)
            try:
                novo = await asyncio.to_thread(saldo.ajustar, alvo, centavos, motivo or "Ajuste da loja")
            except EnvioErro as exc:
                return await interaction.response.send_message(str(exc), ephemeral=True)
            aviso = f"{m('loja_ok')} Ajuste de {'+' if centavos > 0 else '−'}{_reais(abs(centavos))}. Saldo agora: {_reais(novo)}."
        if robux:
            try:
                novo_robux = await asyncio.to_thread(saldo.ajustar_robux, alvo, robux, motivo or "Ajuste da loja")
            except EnvioErro as exc:
                return await interaction.response.send_message(str(exc), ephemeral=True)
            aviso = (aviso + "\n" if aviso else "") + (
                f"{m('loja_ok')} Ajuste de {'+' if robux > 0 else '−'}{_q(abs(robux))} Robux. "
                f"Carteira agora: {_q(novo_robux)} Robux."
            )
        await interaction.response.send_message(
            view=TelaSaldo(interaction.user.id, alvo, aviso=aviso, admin=dono), ephemeral=True
        )
