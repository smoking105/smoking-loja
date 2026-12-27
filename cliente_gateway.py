"""Configuração do gateway de pagamento e da prioridade pelo Discord (cópia self-host).

Só o dono usa. O token nunca é digitado como argumento de comando (ficaria no
histórico): a pessoa escolhe o gateway num menu e digita os dados numa janela
(modal), e a resposta é sempre efêmera.

Todos os gateways da loja aparecem. Os que usam só token/segredo são
configurados inteiros aqui. O Banco Inter também precisa de um certificado em
arquivo: os campos de texto entram aqui, mas o certificado (INTER_CERT,
INTER_KEY, INTER_KEY_SENHA) vai pelas variáveis/arquivo do Discloud.
"""

from __future__ import annotations

import os

import discord
from discord import app_commands

import config_bot
import gateways

# gateway -> campos (variável no .env, rótulo, obrigatório) e nota opcional
_CFG: dict[str, dict] = {
    "pushinpay": {
        "titulo": "PushinPay",
        "campos": [("PUSHINPAY_TOKEN", "Token da PushinPay", True)],
    },
    "mercadopago": {
        "titulo": "Mercado Pago",
        "campos": [
            ("MERCADOPAGO_TOKEN", "Access Token do Mercado Pago", True),
            ("MERCADOPAGO_EMAIL", "E-mail do comprador (opcional)", False),
        ],
    },
    "eclipsepay": {
        "titulo": "Eclipse Pay",
        "campos": [
            ("ECLIPSEPAY_URL", "URL da API EclipsePay", True),
            ("ECLIPSEPAY_TOKEN", "Token da EclipsePay", True),
        ],
    },
    "sharpify": {
        "titulo": "Sharpify",
        "campos": [
            ("SHARPIFY_CLIENT_ID", "Client ID da Sharpify", True),
            ("SHARPIFY_CLIENT_SECRET", "Client Secret da Sharpify", True),
        ],
    },
    "inter": {
        "titulo": "Banco Inter",
        "campos": [
            ("INTER_CLIENT_ID", "Client ID do Inter", True),
            ("INTER_CLIENT_SECRET", "Client Secret do Inter", True),
            ("INTER_CHAVE", "Chave PIX", True),
        ],
        "nota": (
            "O Inter também precisa do certificado (arquivo). Suba o certificado e "
            "configure INTER_CERT, INTER_KEY e INTER_KEY_SENHA pelas variáveis do Discloud."
        ),
    },
}


class _ModalToken(discord.ui.Modal):
    def __init__(self, gid: str) -> None:
        info = _CFG[gid]
        super().__init__(title=f"Configurar {info['titulo']}")
        self.gid = gid
        self._campos: list[tuple[str, discord.ui.TextInput]] = []
        for env, rotulo, obrig in info["campos"]:
            ti = discord.ui.TextInput(
                label=rotulo,
                placeholder="cole aqui",
                required=obrig,
                min_length=0,
                max_length=400,
            )
            self.add_item(ti)
            self._campos.append((env, ti))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        for env, ti in self._campos:
            valor = str(ti.value).strip()
            if valor:
                config_bot.gravar_env(env, valor)
        config_bot.gravar_env("GATEWAY", self.gid)
        info = _CFG[self.gid]
        msg = (
            f"Pronto. Gateway **{info['titulo']}** configurado e ativado. "
            "A loja já pode gerar PIX."
        )
        if info.get("nota"):
            msg += f"\n\n⚠️ {info['nota']}"
        await interaction.response.send_message(msg, ephemeral=True)


class _Selecao(discord.ui.Select):
    def __init__(self) -> None:
        ativo = gateways.nome_ativo()
        opcoes: list[discord.SelectOption] = []
        for g in gateways.lista():
            gid = g["id"]
            if gid not in _CFG:
                continue
            if g["ativo"]:
                estado = "Ativo agora"
            elif g["configurado"]:
                estado = "Configurado"
            else:
                estado = "Não configurado"
            opcoes.append(
                discord.SelectOption(
                    label=g["titulo"],
                    value=gid,
                    description=estado,
                    default=(gid == ativo),
                )
            )
        super().__init__(
            placeholder="Escolha o gateway",
            min_values=1,
            max_values=1,
            options=opcoes,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(_ModalToken(self.values[0]))


class _View(discord.ui.View):
    def __init__(self, dono_id: int) -> None:
        super().__init__(timeout=180)
        self.dono_id = dono_id
        self.add_item(_Selecao())

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.dono_id:
            await interaction.response.send_message(
                "Esse painel é de outra pessoa.", ephemeral=True
            )
            return False
        return True


def registrar(client: discord.Client, bot_modulo) -> None:
    """Adiciona os comandos /gateway e /prioridade à árvore de comandos do bot."""
    dono = getattr(bot_modulo, "_dono", None)

    @client.tree.command(name="gateway", description="(Dono) Configura o gateway de pagamento")
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def gateway_comando(interaction: discord.Interaction) -> None:
        if dono is not None and not dono(interaction):
            await interaction.response.send_message("Só o dono pode usar.", ephemeral=True)
            return
        atual = gateways.titulo_ativo()
        estado = "configurado" if gateways.configurado() else "ainda não configurado"
        await interaction.response.send_message(
            f"Gateway ativo: **{atual}** ({estado}).\n"
            "Escolha abaixo para configurar:",
            view=_View(interaction.user.id),
            ephemeral=True,
        )

    @client.tree.command(
        name="prioridade",
        description="(Dono) Liga ou desliga a entrega prioritária",
    )
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.describe(ativar="Ligar a entrega prioritária? (mais rápida)")
    async def prioridade_comando(interaction: discord.Interaction, ativar: bool) -> None:
        if dono is not None and not dono(interaction):
            await interaction.response.send_message("Só o dono pode usar.", ephemeral=True)
            return
        config_bot.gravar_env("DELIVERY_PRIORIDADE", "1" if ativar else "0")
        estado = "LIGADA" if ativar else "desligada"
        await interaction.response.send_message(
            f"Entrega prioritária {estado}.", ephemeral=True
        )
