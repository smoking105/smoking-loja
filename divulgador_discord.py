"""Telas de cupom e divulgador no Discord.

/painel     (dono) seções Cupons, Divulgadores e Saques
/comissao   (divulgador) cupons, vendas, quanto tem para receber e saque

O Discord aceita no máximo 40 componentes por mensagem, contando os de dentro. O /painel já gasta 16
com a navegação: por isso as listas são curtas e cada item abre numa tela própria.
"""

from __future__ import annotations

import asyncio
import logging
import time
from decimal import Decimal, InvalidOperation

import discord

import comissoes
import loja
import painel_discord as base  # carregado por ele: use só dentro das funções
import personalizar
from fluxo import EnvioErro

SECAO_MAE = {"cupom": "cupons", "divulgador": "divulgadores", "saques": "divulgadores"}
POR_PAGINA = 5
SAQUES_POR_TELA = 4
log = logging.getLogger("bot")
CINZA, AZUL = discord.ButtonStyle.secondary, discord.ButtonStyle.primary
VERDE, VERMELHO = discord.ButtonStyle.success, discord.ButtonStyle.danger


def eh_divulgador(uid: int) -> bool:
    try:
        return comissoes.obter(uid) is not None
    except EnvioErro:
        return False


def _reais_com_sinal(texto: str) -> int:
    """'-5,00' -> -500. ValueError se não for valor."""
    limpo = str(texto or "").strip().replace("−", "-")
    return -base._ler_reais(limpo[1:]) if limpo.startswith("-") else base._ler_reais(limpo.lstrip("+"))


def _inteiro(texto: str) -> int | None:
    limpo = str(texto or "").strip()
    return int(limpo) if limpo else None


def _estado_cupom(cupom: loja.Cupom, usados: int, reservados: int) -> str:
    if not cupom.ativo:
        return "Desativado"
    if cupom.expira and cupom.expira <= time.time():
        return "Expirado"
    if cupom.limite is not None and usados + reservados >= cupom.limite:
        return "Sem usos livres"
    return "Ativo"


def _usos(cupom: loja.Cupom, usados: int, reservados: int) -> str:
    texto = f"{usados} usados · ilimitado" if cupom.limite is None else f"{usados}/{cupom.limite} usados"
    return texto + (f" · {reservados} reservados" if reservados else "")


def _texto(caixa: discord.ui.Container, texto: str) -> None:
    caixa.add_item(discord.ui.TextDisplay(texto[:3900]))


def _linha(caixa: discord.ui.Container, *itens) -> None:
    linha = discord.ui.ActionRow()
    for item in itens:
        linha.add_item(item)
    caixa.add_item(linha)


class Secoes:
    """Seções do /painel. Usa _botao, _novo e interaction_check do Painel."""

    # ---------------- ações comuns

    def _abrir(self, secao: str, alvo: str = "", pagina: int = 0):
        async def acao(interaction: discord.Interaction) -> None:
            await interaction.response.edit_message(view=self._novo(secao, alvo=alvo, pagina=pagina))

        return acao

    def _modal(self, criar):
        async def acao(interaction: discord.Interaction) -> None:
            await interaction.response.send_modal(criar())

        return acao

    def _fazer(self, funcao, *args, aviso: str = "", secao: str | None = None, alvo: str | None = None, **opcoes):
        """Roda a mudança e redesenha. Erro aparece no topo da mesma tela."""
        async def acao(interaction: discord.Interaction) -> None:
            await self._aplicar(interaction, funcao, *args, aviso=aviso, secao=secao, alvo=alvo, **opcoes)

        return acao

    async def _aplicar(self, interaction, funcao, *args, aviso="", secao=None, alvo=None, **opcoes):
        try:
            resultado = await asyncio.to_thread(funcao, *args, **opcoes)
        except EnvioErro as exc:
            await interaction.response.edit_message(view=self._novo(aviso=f"{base.m('plus_nao')} {exc}"))
            return None
        texto = f"{base.m('loja_ok')} {aviso}" if aviso else ""
        await interaction.response.edit_message(view=self._novo(secao, aviso=texto, alvo=alvo))
        return resultado if resultado is not None else True

    def _paginar(self, secao: str, paginas: int) -> list:
        if paginas <= 1:
            return []
        return [
            self._botao("Anterior", "", CINZA, self._abrir(secao, pagina=self.pagina - 1), self.pagina == 0),
            self._botao("Próxima", "", CINZA, self._abrir(secao, pagina=self.pagina + 1), self.pagina >= paginas - 1),
        ]

    # ---------------- cupons

    def _secao_cupons(self, caixa: discord.ui.Container) -> None:
        cupons = list(reversed(loja.listar_cupons()))
        paginas = max(1, (len(cupons) + POR_PAGINA - 1) // POR_PAGINA)
        self.pagina = max(0, min(self.pagina, paginas - 1))
        titulo = f"## {base.m('loja_presente')} Cupons"
        if not cupons:
            titulo += "\nNenhum cupom criado."
        elif paginas > 1:
            titulo += f"\n-# Página {self.pagina + 1} de {paginas}"
        _texto(caixa, titulo)
        inicio = self.pagina * POR_PAGINA
        for cupom, usados, reservados in cupons[inicio:inicio + POR_PAGINA]:
            validade = f" · vence <t:{int(cupom.expira)}:d>" if cupom.expira else ""
            dono = f"\n-# Divulgador: <@{cupom.divulgador_id}>" if cupom.divulgador_id else ""
            caixa.add_item(discord.ui.Section(
                f"**`{cupom.codigo}` · {cupom.percentual}**\n"
                f"-# {_estado_cupom(cupom, usados, reservados)} · {_usos(cupom, usados, reservados)}{validade}{dono}",
                accessory=self._botao("Gerenciar", "", CINZA, self._abrir("cupom", cupom.codigo)),
            ))
        _linha(
            caixa, self._botao("Criar cupom", "", AZUL, self._modal(lambda: ModalCriarCupom(self))),
            *self._paginar("cupons", paginas),
        )

    def _secao_cupom(self, caixa: discord.ui.Container) -> None:
        achado = next((c for c in loja.listar_cupons() if c[0].codigo == self.alvo), None)
        voltar = self._botao("Voltar", "", CINZA, self._abrir("cupons"))
        if achado is None:
            _texto(caixa, "Esse cupom não existe mais.")
            return _linha(caixa, voltar)
        cupom, usados, reservados = achado
        n = loja.numeros_do_cupom(cupom.codigo)
        linhas = [
            f"## Cupom `{cupom.codigo}`",
            f"- **Desconto:** {cupom.percentual}",
            f"- **Situação:** {_estado_cupom(cupom, usados, reservados)} · {_usos(cupom, usados, reservados)}",
            f"- **Por pessoa:** {f'até {cupom.por_cliente} vez(es)' if cupom.por_cliente else 'sem limite'}",
            f"- **Validade:** {f'<t:{int(cupom.expira)}:f>' if cupom.expira else 'não expira'}",
        ]
        if cupom.divulgador_id:
            pontos = comissoes.pontos_do_cupom(cupom)
            de_onde = "só deste cupom" if cupom.comissao_pontos else "a do divulgador"
            valor = f"{comissoes.texto_pontos(pontos)} ({de_onde})" if pontos else "nenhuma, divulgador pausado"
            linhas.append(f"- **Divulgador:** <@{cupom.divulgador_id}> · comissão {valor}")
        else:
            linhas.append("- **Divulgador:** nenhum, não gera comissão")
        linhas.append(
            f"- **Resultado:** {n['pagos']} pedido(s) pago(s) de {n['clientes']} cliente(s) · "
            f"{base._reais(n['vendido'])} recebidos · {base._reais(n['desconto'])} em desconto · "
            f"{base._reais(n['comissao'])} em comissão"
        )
        linhas.append("-# Mudanças valem só para os próximos pedidos.")
        _texto(caixa, "\n".join(linhas))

        pessoas = comissoes.listar()
        if pessoas:
            opcoes = [discord.SelectOption(label="Sem divulgador", value="0", default=not cupom.divulgador_id)]
            if cupom.divulgador_id in pessoas:  # o atual sempre aparece, mesmo com a lista cheia
                pessoas.remove(cupom.divulgador_id)
                pessoas.insert(0, cupom.divulgador_id)
            opcoes += [_opcao(uid, uid == cupom.divulgador_id) for uid in pessoas[:24]]
            seletor = discord.ui.Select(placeholder="Divulgador deste cupom", options=opcoes)

            async def escolher(interaction: discord.Interaction) -> None:
                await self._aplicar(
                    interaction, loja.vincular_cupom, cupom.codigo, int(seletor.values[0]), aviso="Divulgador salvo.",
                )

            seletor.callback = escolher
            _linha(caixa, seletor)
        else:
            _texto(caixa, "-# Para pagar comissão neste cupom, cadastre a pessoa em **Divulgadores**.")
        acoes = [
            self._botao("Desativar" if cupom.ativo else "Ativar", "", CINZA if cupom.ativo else VERDE,
                        self._fazer(loja.definir_cupom_ativo, cupom.codigo, not cupom.ativo)),
            self._botao("Editar", "", AZUL, self._modal(lambda: ModalEditarCupom(self, cupom))),
        ]
        if cupom.divulgador_id:
            acoes.append(self._botao("Comissão", "", AZUL, self._modal(lambda: ModalComissaoCupom(self, cupom))))
        acoes += [self._botao("Apagar", "", VERMELHO, self._modal(lambda: ModalApagarCupom(self, cupom.codigo))), voltar]
        _linha(caixa, *acoes)

    # ---------------- divulgadores

    def _secao_divulgadores(self, caixa: discord.ui.Container) -> None:
        pessoas = [(uid, comissoes.obter(uid), comissoes.resumo(uid)) for uid in comissoes.listar()]
        pessoas.sort(key=lambda p: -p[2].vendido)
        pendentes = comissoes.saques_pendentes()
        paginas = max(1, (len(pessoas) + POR_PAGINA - 1) // POR_PAGINA)
        self.pagina = max(0, min(self.pagina, paginas - 1))
        titulo = (
            f"## {base.m('loja_pessoa')} Divulgadores\n"
            f"- **Comissão padrão:** {comissoes.texto_pontos(comissoes.config('comissao_pontos'))} · "
            f"**saque mínimo:** {base._reais(comissoes.config('saque_minimo'))}\n"
            f"- **A pagar:** {base._reais(sum(max(0, r.disponivel) for _u, _d, r in pessoas))} disponíveis · "
            f"{len(pendentes)} saque(s) esperando você ({base._reais(sum(s['centavos'] for s in pendentes))})\n"
            "-# A comissão é sobre o valor com desconto, sem a taxa do PIX, e libera quando o pedido é entregue. "
            "A pessoa acompanha e saca em `/comissao`."
        )
        if not pessoas:
            titulo += "\n\nNenhum divulgador ainda. Adicione a pessoa e crie um cupom para ela."
        elif paginas > 1:
            titulo += f"\n-# Página {self.pagina + 1} de {paginas}, de quem mais vendeu para quem menos vendeu"
        _texto(caixa, titulo)
        inicio = self.pagina * POR_PAGINA
        for uid, dados, r in pessoas[inicio:inicio + POR_PAGINA]:
            pausado = "" if dados.get("ativo", True) else " · pausado"
            caixa.add_item(discord.ui.Section(
                f"**<@{uid}>** · {comissoes.texto_pontos(dados['comissao_pontos'])}{pausado}\n"
                f"-# {r.vendas} venda(s) · {base._reais(r.vendido)} vendidos · {base._reais(r.disponivel)} disponíveis",
                accessory=self._botao("Abrir", "", CINZA, self._abrir("divulgador", str(uid))),
            ))
        _linha(
            caixa,
            self._botao("Adicionar", "", AZUL, self._modal(lambda: ModalDivulgador(self))),
            self._botao(f"Saques ({len(pendentes)})", "", VERDE if pendentes else CINZA, self._abrir("saques")),
            self._botao("Configurar", "", CINZA, self._modal(lambda: ModalConfig(self))),
            *self._paginar("divulgadores", paginas),
        )

    def _secao_divulgador(self, caixa: discord.ui.Container) -> None:
        uid = int(self.alvo or 0)
        dados = comissoes.obter(uid)
        voltar = self._botao("Voltar", "", CINZA, self._abrir("divulgadores"))
        if dados is None:
            _texto(caixa, "Essa pessoa não é mais divulgadora.")
            return _linha(caixa, voltar)
        ativo = dados.get("ativo", True)
        pausa = "" if ativo else (
            "\n- **Pausado:** os cupons continuam dando desconto, mas venda nova não gera comissão. "
            "O que já ganhou pode ser sacado."
        )
        _texto(caixa, (
            f"## Divulgador <@{uid}>\n- **Comissão:** {comissoes.texto_pontos(dados['comissao_pontos'])}{pausa}\n"
            f"{_numeros(comissoes.resumo(uid))}\n{_lista_cupons(uid)}"
        ))
        _linha(
            caixa,
            self._botao("Criar cupom", "", AZUL, self._modal(lambda: ModalCriarCupom(self, uid))),
            self._botao("Comissão %", "", AZUL, self._modal(lambda: ModalComissao(self, uid, dados["comissao_pontos"]))),
            self._botao("Ajustar valor", "", CINZA, self._modal(lambda: ModalAjusteComissao(self, uid))),
            self._botao("Histórico", "", CINZA, _mostrar_historico(uid)),
        )
        _linha(
            caixa,
            self._botao("Pausar" if ativo else "Retomar", "", CINZA if ativo else VERDE,
                        self._fazer(comissoes.definir_ativo, uid, not ativo)),
            self._botao("Remover", "", VERMELHO, self._fazer_remover(uid)),
            voltar,
        )

    def _fazer_remover(self, uid: int):
        async def acao(interaction: discord.Interaction) -> None:
            try:
                await asyncio.to_thread(comissoes.remover, uid)
            except EnvioErro as exc:
                return await interaction.response.edit_message(view=self._novo(aviso=f"{base.m('plus_nao')} {exc}"))
            await interaction.response.edit_message(view=self._novo(
                "divulgadores", alvo="", pagina=0,
                aviso=f"{base.m('loja_ok')} <@{uid}> saiu dos divulgadores. Os cupons continuam, sem comissão.",
            ))

        return acao

    # ---------------- saques

    def _secao_saques(self, caixa: discord.ui.Container) -> None:
        pendentes = comissoes.saques_pendentes()
        texto = f"## {base.m('loja_pix')} Saques esperando você"
        if not pendentes:
            texto += "\nNenhum saque pendente."
        else:
            texto += "\n-# Faça o PIX no seu banco e depois clique em **Já paguei**. O bot não envia PIX sozinho."
            if len(pendentes) > SAQUES_POR_TELA:
                texto += f"\n-# Mostrando os {SAQUES_POR_TELA} mais antigos de {len(pendentes)}."
        _texto(caixa, texto)
        for saque in pendentes[:SAQUES_POR_TELA]:
            _texto(caixa, (
                f"**{base._reais(saque['centavos'])}** para <@{saque['divulgador']}> · `{saque['id']}` · "
                f"<t:{int(saque['criado'])}:R>\nChave PIX: `{saque['chave']}`"
            ))
            _linha(
                caixa, self._botao("Já paguei", "", VERDE, self._pagar(saque)),
                self._botao("Recusar", "", VERMELHO, self._modal(lambda s=saque: ModalRecusar(self, s))),
            )
        _linha(caixa, self._botao("Voltar", "", CINZA, self._abrir("divulgadores")))

    def _pagar(self, saque: dict):
        async def acao(interaction: discord.Interaction) -> None:
            feito = await self._aplicar(
                interaction, comissoes.fechar_saque, saque["id"], True,
                aviso=f"Saque `{saque['id']}` marcado como pago.",
            )
            if feito:
                await _avisar(saque["divulgador"], (
                    f"{base.m('loja_ok')} Seu saque **{saque['id']}** de {base._reais(saque['centavos'])} foi pago por PIX."
                ))

        return acao


def _opcao(uid: int, marcada: bool = False) -> discord.SelectOption:
    dados = comissoes.obter(uid) or {}
    return discord.SelectOption(
        label=str(dados.get("nome") or uid)[:100], value=str(uid), default=marcada,
        description=f"{comissoes.texto_pontos(int(dados.get('comissao_pontos') or 0))} · ID {uid}"[:100],
    )


def _numeros(r: comissoes.Resumo) -> str:
    linhas = [
        f"- **Disponível para sacar:** {base._reais(r.disponivel)}",
        f"- **A liberar:** {base._reais(r.a_liberar)} (pedido pago, ainda não entregue)",
        f"- **Em saque:** {base._reais(r.em_saque)} · **já recebido:** {base._reais(r.sacado)}",
        f"- **Vendas entregues:** {r.vendas} para {r.clientes} cliente(s) · {base._reais(r.vendido)} vendidos",
        f"- **Comissão ganha:** {base._reais(r.ganho)} no total · {base._reais(r.ganho_30d)} em 30 dias",
    ]
    if r.em_analise:
        linhas.insert(2, f"- **Em análise:** {base._reais(r.em_analise)} (pedido com problema, libera se for entregue)")
    if r.ajustes:
        linhas.append(f"- **Ajustes da loja:** {base._reais(r.ajustes)}")
    return "\n".join(linhas)


def _lista_cupons(uid: int) -> str:
    linhas = []
    for cupom, usados, reservados in reversed(loja.listar_cupons()):
        if cupom.divulgador_id != uid:
            continue
        pontos = comissoes.pontos_do_cupom(cupom)
        linhas.append(
            f"- `{cupom.codigo}` · {cupom.percentual} de desconto · {comissoes.texto_pontos(pontos)} de comissão · "
            f"{_usos(cupom, usados, reservados)} · {_estado_cupom(cupom, usados, reservados)}"
        )
    if not linhas:
        return "**Cupons:** nenhum ainda."
    resto = f"\n-# E mais {len(linhas) - 12}." if len(linhas) > 12 else ""
    return "**Cupons**\n" + "\n".join(linhas[:12]) + resto


def _mostrar_historico(uid: int):
    async def acao(interaction: discord.Interaction) -> None:
        itens = await asyncio.to_thread(comissoes.historico, uid, 15)
        linhas = []
        for quando, centavos, texto in itens:
            sinal = "+" if centavos > 0 else "−" if centavos < 0 else ""
            linhas.append(f"`{sinal}{base._reais(abs(centavos))}` {texto} · <t:{int(quando)}:d>")
        await interaction.response.send_message(
            ("**Histórico**\n" + "\n".join(linhas))[:1990] if linhas else "Nada no histórico ainda.",
            ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
        )

    return acao


async def _avisar(uid: int | str, texto: str) -> None:
    try:
        await base.avisar_cliente(int(uid), texto)
    except Exception:  # noqa: BLE001  DM fechada não pode atrapalhar a loja
        log.info("Comissão: não consegui avisar %s.", uid)


async def avisar_vendas() -> None:
    """Conta ao divulgador as vendas entregues desde a última volta."""
    for pedido in await asyncio.to_thread(comissoes.para_avisar):
        r = await asyncio.to_thread(comissoes.resumo, pedido.divulgador_id)
        await _avisar(pedido.divulgador_id, (
            f"{base.m('loja_presente')} Venda com o seu cupom `{pedido.cupom}`: "
            f"**+{base._reais(pedido.comissao_centavos)}** de comissão.\n"
            f"-# Disponível: {base._reais(r.disponivel)}. Veja e saque em `/comissao`."
        ))


# ---------------------------------------------------------------- tela do divulgador


async def abrir(interaction: discord.Interaction) -> None:
    try:
        dados = await asyncio.to_thread(comissoes.obter, interaction.user.id)
    except EnvioErro:
        log.exception("Comissão: arquivo ilegível.")
        return await interaction.response.send_message("As comissões estão fora do ar. Avise a loja.", ephemeral=True)
    if dados is None:
        return await interaction.response.send_message(
            "Você ainda não é divulgador desta loja. Fale com o dono para ganhar um cupom.", ephemeral=True,
        )
    await interaction.response.send_message(view=TelaComissao(interaction.user.id), ephemeral=True)


class TelaComissao(discord.ui.LayoutView):
    def __init__(self, uid: int, aviso: str = "") -> None:
        super().__init__(timeout=900)
        self.uid = uid
        dados = comissoes.obter(uid) or {"comissao_pontos": 0, "ativo": False}
        r = comissoes.resumo(uid)
        minimo = comissoes.config("saque_minimo")
        carteira = personalizar.saldo_opcao("pagar_com_saldo")  # desligada, o saldo ficaria preso
        caixa = discord.ui.Container(accent_colour=personalizar.cor("saldo"))
        if aviso:
            _texto(caixa, aviso)
        pausado = "" if dados.get("ativo", True) else "\n-# Suas vendas novas estão sem comissão por enquanto. Fale com a loja."
        _texto(caixa, f"## {base.m('loja_presente')} Suas comissões{pausado}\n{_numeros(r)}")
        caixa.add_item(discord.ui.Separator(spacing=base.PEQUENO))
        _texto(caixa, (
            f"{_lista_cupons(uid)}\n-# O cliente coloca o código em **Aplicar cupom**, no carrinho. A comissão libera "
            "quando o pedido é entregue. Compra sua com o seu próprio cupom não gera comissão."
        ))
        caixa.add_item(discord.ui.Separator(spacing=base.PEQUENO))
        botoes = (
            ("Sacar por PIX", VERDE, "loja_pix", self._sacar, r.disponivel < minimo or bool(r.em_saque)),
            ("Usar na loja", AZUL, "loja_carrinho", self._usar, r.disponivel <= 0 or not carteira),
            ("Histórico", CINZA, "loja_sacola", _mostrar_historico(uid), False),
            ("Atualizar", CINZA, "loja_tempo", self._atualizar, False),
        )
        linha = discord.ui.ActionRow()
        for rotulo, estilo, emoji, acao, desligado in botoes:
            botao = discord.ui.Button(label=rotulo, style=estilo, emoji=base.m(emoji), disabled=desligado)
            botao.callback = acao
            linha.add_item(botao)
        caixa.add_item(linha)
        dica = " Usar na loja não tem mínimo e cai na hora na sua carteira." if carteira else ""
        _texto(caixa, f"-# Saque mínimo por PIX: {base._reais(minimo)}.{dica}")
        self.add_item(caixa)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.uid:
            await interaction.response.send_message("Essa tela é de outra pessoa.", ephemeral=True)
            return False
        return True

    async def _atualizar(self, interaction: discord.Interaction) -> None:
        await interaction.response.edit_message(view=TelaComissao(self.uid))

    async def _sacar(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalSaque(self.uid))

    async def _usar(self, interaction: discord.Interaction) -> None:
        await interaction.response.send_modal(ModalUsarNaLoja(self.uid))


def _campo_valor(uid: int) -> discord.ui.TextInput:
    livre = max(0, comissoes.resumo(uid).disponivel)
    return discord.ui.TextInput(default=f"{livre / 100:.2f}".replace(".", ","), max_length=12)


class ModalSaque(discord.ui.Modal, title="Sacar comissão por PIX"):
    def __init__(self, uid: int) -> None:
        super().__init__()
        self.uid = uid
        self.valor = _campo_valor(uid)
        self.chave = discord.ui.TextInput(default=comissoes.ultima_chave(uid) or None, min_length=5, max_length=140)
        self.add_item(discord.ui.Label(text="Valor (R$)", component=self.valor))
        self.add_item(discord.ui.Label(
            text="Sua chave PIX", description="A loja paga nessa chave. Confira antes de enviar.", component=self.chave,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            saque = await asyncio.to_thread(
                comissoes.pedir_saque, self.uid, base._ler_reais(self.valor.value), self.chave.value,
            )
        except ValueError:
            return await interaction.response.send_message("Digite um valor, ex.: 25,00.", ephemeral=True)
        except EnvioErro as exc:
            return await interaction.response.send_message(f"{base.m('plus_nao')} {exc}", ephemeral=True)
        await interaction.response.edit_message(view=TelaComissao(
            self.uid, f"{base.m('loja_ok')} Saque `{saque['id']}` pedido. Você recebe uma DM quando a loja pagar.",
        ))
        import loja_discord

        await loja_discord._avisar_dono(
            f"{base.m('loja_pix')} <@{self.uid}> pediu um saque de comissão de **{base._reais(saque['centavos'])}** "
            f"(`{saque['id']}`). Veja a chave e marque como pago em `/painel` > **Divulgadores** > **Saques**."
        )


class ModalUsarNaLoja(discord.ui.Modal, title="Usar comissão na loja"):
    def __init__(self, uid: int) -> None:
        super().__init__()
        self.uid = uid
        self.valor = _campo_valor(uid)
        self.add_item(discord.ui.Label(
            text="Valor (R$)", description="Vira saldo na sua carteira da loja. Não volta para saque por PIX.",
            component=self.valor,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            saque = await asyncio.to_thread(comissoes.usar_na_loja, self.uid, base._ler_reais(self.valor.value))
        except ValueError:
            return await interaction.response.send_message("Digite um valor, ex.: 25,00.", ephemeral=True)
        except EnvioErro as exc:
            return await interaction.response.send_message(f"{base.m('plus_nao')} {exc}", ephemeral=True)
        await interaction.response.edit_message(view=TelaComissao(
            self.uid, f"{base.m('loja_ok')} {base._reais(saque['centavos'])} foram para a sua carteira. Veja em `/saldo`.",
        ))


# ---------------------------------------------------------------- janelas do dono


class _ModalDoPainel(discord.ui.Modal):
    def __init__(self, painel, **opcoes) -> None:
        super().__init__(**opcoes)
        self.painel = painel

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await self.painel.interaction_check(interaction)

    async def _erro(self, interaction: discord.Interaction, texto: str) -> None:
        await interaction.response.send_message(f"{base.m('plus_nao')} {texto}", ephemeral=True)


def _curto(padrao: str = "", exemplo: str = "", obrigatorio: bool = False, maximo: int = 7) -> discord.ui.TextInput:
    return discord.ui.TextInput(default=padrao or None, placeholder=exemplo or None, required=obrigatorio, max_length=maximo)


class ModalCriarCupom(_ModalDoPainel, title="Criar cupom"):
    def __init__(self, painel, divulgador_id: int = 0) -> None:
        super().__init__(painel)
        self.divulgador_id, self.pessoa = divulgador_id, None
        self.codigo = _curto(exemplo="PROMO10", obrigatorio=True, maximo=32)
        self.desconto = _curto(exemplo="Ex.: 10 ou 12,5", obrigatorio=True, maximo=6)
        self.usos = _curto(exemplo="Em branco para ilimitado")
        self.dias = _curto(exemplo="Em branco para não expirar", maximo=4)
        self.add_item(discord.ui.Label(text="Código", component=self.codigo))
        self.add_item(discord.ui.Label(
            text="Desconto (%)", description="Cupom de divulgador pode ser 0: só marca a venda.", component=self.desconto,
        ))
        self.add_item(discord.ui.Label(text="Limite de usos", component=self.usos))
        self.add_item(discord.ui.Label(text="Validade em dias", component=self.dias))
        pessoas = [] if divulgador_id else comissoes.listar()[:25]
        if pessoas:
            self.pessoa = discord.ui.Select(
                placeholder="Nenhum", required=False, min_values=0, max_values=1, options=[_opcao(uid) for uid in pessoas],
            )
            self.add_item(discord.ui.Label(text="Divulgador (opcional)", component=self.pessoa))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        escolhido = int(self.pessoa.values[0]) if self.pessoa and self.pessoa.values else self.divulgador_id
        try:
            desconto = Decimal(self.desconto.value.replace("%", "").strip().replace(",", "."))
            cupom = await asyncio.to_thread(
                loja.criar_cupom, self.codigo.value, desconto, _inteiro(self.usos.value), _inteiro(self.dias.value),
                divulgador_id=escolhido,
            )
        except (InvalidOperation, ValueError):
            return await self._erro(interaction, "Use um número no desconto e números inteiros nos usos e na validade.")
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(
            "cupom", alvo=cupom.codigo, aviso=f"{base.m('loja_ok')} Cupom `{cupom.codigo}` criado.",
        ))


class ModalEditarCupom(_ModalDoPainel, title="Editar cupom"):
    def __init__(self, painel, cupom: loja.Cupom) -> None:
        super().__init__(painel)
        self.cupom = cupom
        self.desconto = _curto(cupom.percentual.rstrip("%"), obrigatorio=True, maximo=6)
        self.usos = _curto(str(cupom.limite or ""), "Em branco para ilimitado")
        self.por_cliente = _curto(str(cupom.por_cliente or ""), "Em branco para sem limite")
        self.dias = _curto(exemplo="Em branco mantém como está", maximo=4)
        self.add_item(discord.ui.Label(text="Desconto (%)", component=self.desconto))
        self.add_item(discord.ui.Label(text="Limite de usos no total", component=self.usos))
        self.add_item(discord.ui.Label(text="Limite de usos por pessoa", component=self.por_cliente))
        self.add_item(discord.ui.Label(
            text="Nova validade em dias", description="Conta a partir de agora. 0 tira a validade.", component=self.dias,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            desconto = Decimal(self.desconto.value.replace("%", "").strip().replace(",", "."))
            dias = _inteiro(self.dias.value)
            await asyncio.to_thread(
                loja.editar_cupom, self.cupom.codigo, desconto, _inteiro(self.usos.value), dias or None,
                _inteiro(self.por_cliente.value), manter_validade=dias is None,
            )
        except (InvalidOperation, ValueError):
            return await self._erro(interaction, "Use um número no desconto e números inteiros nos outros campos.")
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(aviso=f"{base.m('loja_ok')} Cupom salvo."))


class ModalApagarCupom(_ModalDoPainel, title="Apagar cupom"):
    def __init__(self, painel, codigo: str) -> None:
        super().__init__(painel)
        self.codigo = codigo
        self.campo = _curto(exemplo=codigo, obrigatorio=True, maximo=32)
        self.add_item(discord.ui.Label(
            text="Digite o código para confirmar", description="Pedidos e comissões já feitos continuam valendo.",
            component=self.campo,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if self.campo.value.strip().upper() != self.codigo:
            return await self._erro(interaction, "O código não confere. O cupom não foi apagado.")
        try:
            await asyncio.to_thread(loja.apagar_cupom, self.codigo)
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(
            "cupons", alvo="", pagina=0, aviso=f"{base.m('loja_ok')} Cupom `{self.codigo}` apagado.",
        ))


class ModalComissaoCupom(_ModalDoPainel, title="Comissão deste cupom"):
    def __init__(self, painel, cupom: loja.Cupom) -> None:
        super().__init__(painel)
        self.cupom = cupom
        atual = comissoes.texto_pontos(cupom.comissao_pontos).rstrip("%") if cupom.comissao_pontos else ""
        self.campo = _curto(atual, "Em branco usa a do divulgador", maximo=6)
        self.add_item(discord.ui.Label(text="Comissão (%)", component=self.campo))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            pontos = comissoes.ler_pontos(self.campo.value) if self.campo.value.strip() else None
            await asyncio.to_thread(loja.comissao_do_cupom, self.cupom.codigo, pontos)
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(aviso=f"{base.m('loja_ok')} Comissão salva."))


class ModalDivulgador(_ModalDoPainel, title="Adicionar divulgador"):
    def __init__(self, painel) -> None:
        super().__init__(painel)
        self.pessoa = discord.ui.UserSelect(placeholder="Escolha a pessoa", required=False, min_values=0, max_values=1)
        self.id_texto = _curto(exemplo="Se a pessoa não aparecer na lista", maximo=20)
        self.comissao = _curto(exemplo=f"Em branco: {comissoes.texto_pontos(comissoes.config('comissao_pontos'))}", maximo=6)
        self.add_item(discord.ui.Label(text="Pessoa", component=self.pessoa))
        self.add_item(discord.ui.Label(text="Ou o ID do Discord", component=self.id_texto))
        self.add_item(discord.ui.Label(text="Comissão (%)", component=self.comissao))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        alvo = self.pessoa.values[0] if self.pessoa.values else None
        try:
            pontos = comissoes.ler_pontos(self.comissao.value) if self.comissao.value.strip() else None
            if alvo is None:
                bruto = self.id_texto.value.strip()
                if not bruto.isdigit() or not 15 <= len(bruto) <= 20:
                    return await self._erro(interaction, "Escolha a pessoa na lista ou cole o ID dela.")
                alvo = await interaction.client.fetch_user(int(bruto))
            if alvo.bot:
                return await self._erro(interaction, "Um bot não pode ser divulgador.")
            await asyncio.to_thread(comissoes.adicionar, alvo.id, alvo.display_name, pontos)
        except discord.HTTPException:
            return await self._erro(interaction, "Não achei ninguém com esse ID.")
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(
            "divulgador", alvo=str(alvo.id),
            aviso=f"{base.m('loja_ok')} <@{alvo.id}> agora é divulgador. Falta criar o cupom dele em **Criar cupom**.",
        ))
        await _avisar(alvo.id, (
            f"{base.m('loja_presente')} Você agora é divulgador da loja! Use `/comissao` para ver seus cupons, "
            "suas vendas e sacar a comissão."
        ))


class ModalComissao(_ModalDoPainel, title="Comissão do divulgador"):
    def __init__(self, painel, uid: int, pontos: int) -> None:
        super().__init__(painel)
        self.uid = uid
        self.campo = _curto(comissoes.texto_pontos(pontos).rstrip("%"), obrigatorio=True, maximo=6)
        self.add_item(discord.ui.Label(
            text="Comissão (%)", description="Vale para as próximas vendas.", component=self.campo,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            await asyncio.to_thread(comissoes.mudar_comissao, self.uid, comissoes.ler_pontos(self.campo.value))
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(aviso=f"{base.m('loja_ok')} Comissão salva."))


class ModalAjusteComissao(_ModalDoPainel, title="Ajustar comissão"):
    def __init__(self, painel, uid: int) -> None:
        super().__init__(painel)
        self.uid = uid
        self.valor = _curto(exemplo="ex.: 10,00 ou -5,00", obrigatorio=True, maximo=12)
        self.motivo = _curto(exemplo="ex.: bônus, venda devolvida", obrigatorio=True, maximo=100)
        self.add_item(discord.ui.Label(
            text="Valor (R$)", description="Com menos na frente, desconta. O divulgador vê no histórico.", component=self.valor,
        ))
        self.add_item(discord.ui.Label(text="Motivo", component=self.motivo))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            novo = await asyncio.to_thread(comissoes.ajustar, self.uid, _reais_com_sinal(self.valor.value), self.motivo.value)
        except ValueError:
            return await self._erro(interaction, "Digite um valor, ex.: 10,00 ou -5,00.")
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(
            aviso=f"{base.m('loja_ok')} Ajuste feito. Disponível agora: {base._reais(novo)}.",
        ))


class ModalConfig(_ModalDoPainel, title="Configurar comissões"):
    def __init__(self, painel) -> None:
        super().__init__(painel)
        self.comissao = _curto(comissoes.texto_pontos(comissoes.config("comissao_pontos")).rstrip("%"), obrigatorio=True, maximo=6)
        self.minimo = _curto(f"{comissoes.config('saque_minimo') / 100:.2f}".replace(".", ","), obrigatorio=True, maximo=12)
        self.add_item(discord.ui.Label(
            text="Comissão padrão (%)", description="Para quem você adicionar daqui para frente.", component=self.comissao,
        ))
        self.add_item(discord.ui.Label(text="Saque mínimo por PIX (R$)", component=self.minimo))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        try:
            await asyncio.to_thread(
                comissoes.mudar_config, comissoes.ler_pontos(self.comissao.value), base._ler_reais(self.minimo.value),
            )
        except ValueError:
            return await self._erro(interaction, "Digite o saque mínimo em reais, ex.: 10,00.")
        except EnvioErro as exc:
            return await self._erro(interaction, str(exc))
        await interaction.response.edit_message(view=self.painel._novo(aviso=f"{base.m('loja_ok')} Configuração salva."))


class ModalRecusar(_ModalDoPainel, title="Recusar saque"):
    def __init__(self, painel, saque: dict) -> None:
        super().__init__(painel)
        self.saque = saque
        self.motivo = _curto(exemplo="ex.: chave PIX errada", obrigatorio=True, maximo=200)
        self.add_item(discord.ui.Label(
            text="Motivo", description="O divulgador recebe esse texto e o valor volta para ele.", component=self.motivo,
        ))

    async def on_submit(self, interaction: discord.Interaction) -> None:
        saque, motivo = self.saque, self.motivo.value.strip()
        feito = await self.painel._aplicar(
            interaction, comissoes.fechar_saque, saque["id"], False, motivo, aviso=f"Saque `{saque['id']}` recusado.",
        )
        if feito:
            await _avisar(saque["divulgador"], (
                f"{base.m('plus_nao')} Seu saque **{saque['id']}** de {base._reais(saque['centavos'])} foi recusado: "
                f"{motivo}\n-# O valor voltou para o seu disponível."
            ))
