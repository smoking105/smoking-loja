"""Personalização da loja feita pelo /painel: mensagens, cores, emojis, saldo e cargos.

Tudo fica em dados/personalizar.json. As mensagens aceitam variáveis entre chaves
({cliente}, {robux}, {valor}...), emojis do bot ({e:loja_ok}) e quebra de linha (\\n).
"""

from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parent / "dados" / "personalizar.json"
_trava = threading.RLock()
_cache: dict | None = None

# ---------------------------------------------------------------- cores

CORES_PADRAO = {
    "principal": 0x8B5CF6,   # painel da loja e /painel
    "carrinho": 0x38BDF8,
    "aguardando": 0x38BDF8,  # PIX esperando pagamento
    "entregando": 0x8B5CF6,
    "entregue": 0x22C55E,
    "problema": 0xEF4444,
    "cancelado": 0x5B5B7A,
    "saldo": 0x22C55E,
}
NOMES_CORES = {
    "principal": "Principal (painel da loja)",
    "carrinho": "Carrinho",
    "aguardando": "Aguardando PIX",
    "entregando": "Entregando",
    "entregue": "Entregue",
    "problema": "Problema",
    "cancelado": "Cancelado / expirado",
    "saldo": "Saldo",
}

# ---------------------------------------------------------------- emojis

TEMAS = {
    "roxo": {"nome": "Roxo (padrão do envio)", "paradas": ["#F0ABFC", "#C084FC", "#7C3AED"], "brilho": "#A855F7",
             "passos": [0.0, 0.45, 1.0], "alfa": 0.65},
    "ceu": {"nome": "Céu (padrão da loja)", "paradas": ["#7DD3FC", "#A78BFA", "#F472B6"], "brilho": "#A78BFA"},
    "azul": {"nome": "Azul", "paradas": ["#67E8F9", "#3B82F6", "#1D4ED8"], "brilho": "#3B82F6"},
    "verde": {"nome": "Verde", "paradas": ["#BEF264", "#22C55E", "#047857"], "brilho": "#22C55E"},
    "vermelho": {"nome": "Vermelho", "paradas": ["#FCA5A5", "#EF4444", "#991B1B"], "brilho": "#EF4444"},
    "dourado": {"nome": "Dourado", "paradas": ["#FDE68A", "#F59E0B", "#B45309"], "brilho": "#F59E0B"},
    "rosa": {"nome": "Rosa", "paradas": ["#FBCFE8", "#EC4899", "#9D174D"], "brilho": "#EC4899"},
    "branco": {"nome": "Branco", "paradas": ["#FFFFFF", "#E5E7EB", "#9CA3AF"], "brilho": "#FFFFFF"},
    "neon": {"nome": "Neon", "paradas": ["#22D3EE", "#A3E635", "#FACC15"], "brilho": "#22D3EE"},
}
TEMA_PADRAO = {"loja": "ceu", "envio": "roxo"}

# ---------------------------------------------------------------- mensagens

MENSAGENS_PADRAO = {
    "menu": (
        "{e:loja_robux} **Compre Robux via Plus** · pague no PIX e receba direto no seu @username.\\n"
        "-# {e:loja_presente} Entrega automática · mínimo de {minimo} Robux por conta · "
        "o valor exato aparece no carrinho antes de pagar."
    ),
    "pago": "Pagamento do pedido {pedido} aprovado! Já estou enviando {robux} Robux para {contas}.",
    "entregue": (
        "Pedido {pedido} entregue! {robux} Robux enviados para {contas}. "
        "Se aparecer pendente no Roblox, é só aceitar a transferência."
    ),
    "entregue_tela": "Os Robux já estão na conta. Obrigado pela compra!",
    "problema": (
        "Pagamento do pedido {pedido} recebido, mas deu um problema na entrega. "
        "Já fui avisado e resolvo com você aqui."
    ),
    "carteira": (
        "{e:loja_dinheiro} Pedido {pedido}: {conta} não pôde receber agora (a Roblox recusou o envio). "
        "Nada foi perdido: **{falta} Robux** foram para a sua carteira. "
        "Use em outro @username no carrinho, com **Usar Robux da carteira**."
    ),
    "compra_publica": "{cliente} comprou **{robux} Robux** por **{valor}** para {contas}.",
    "deposito": (
        "{e:loja_dinheiro} Depósito de **{valor}** confirmado! "
        "Sua carteira: **{saldo}** e **{carteira} Robux**."
    ),
    "topico": (
        "{e:loja_carrinho} Olá {cliente}! Este é o seu atendimento: o carrinho, o PIX e a entrega "
        "ficam aqui neste tópico. Qualquer dúvida, é só escrever."
    ),
    "topico_fim": (
        "{e:loja_ok} Pedido {pedido} finalizado! Este tópico fecha em 1 minuto. "
        "Obrigado pela compra! Para comprar de novo, use o **Comprar Robux** do menu."
    ),
    "topico_cancelado": (
        "{e:loja_tempo} O pedido {pedido} foi cancelado (o PIX não foi pago). Este tópico fecha em 1 minuto. "
        "Se você pagou, fique tranquilo: o bot confere e reabre aqui com a entrega."
    ),
    "cargo": "{e:loja_presente} Parabéns {cliente}! Você ganhou o cargo **{cargo}** em {servidor} por já ter gasto **{gasto}**.",
}
NOMES_MENSAGENS = {
    "menu": "Texto do /menu (painel da loja)",
    "pago": "Pagamento aprovado",
    "entregue": "Pedido entregue (aviso)",
    "entregue_tela": "Pedido entregue (linha na tela)",
    "problema": "Problema na entrega",
    "carteira": "Robux que não saíram foram para a carteira",
    "compra_publica": "Aviso de compra no canal",
    "deposito": "Depósito de saldo confirmado",
    "topico": "Boas-vindas no tópico da compra",
    "topico_fim": "Tópico fechando (compra finalizada)",
    "topico_cancelado": "Tópico fechando (pedido cancelado ou vencido)",
    "cargo": "Cargo novo ganho",
}
VARIAVEIS = {
    "{cliente}": "menção do cliente (@pessoa)",
    "{nome}": "nome do cliente no Discord",
    "{pedido}": "código do pedido (SS-XXXXXX)",
    "{robux}": "Robux do pedido",
    "{valor}": "valor do pedido / depósito",
    "{contas}": "@usernames do Roblox que recebem",
    "{conta}": "conta que não pôde receber (mensagem da carteira)",
    "{falta}": "Robux que foram para a carteira (mensagem da carteira)",
    "{saldo}": "saldo em reais da carteira do cliente",
    "{carteira}": "Robux na carteira do cliente",
    "{gasto}": "total que o cliente já gastou",
    "{compras}": "quantos pedidos o cliente já recebeu",
    "{cargo}": "cargo ganho (mensagem de cargo)",
    "{servidor}": "nome do servidor (mensagem de cargo)",
    "{minimo}": "mínimo de Robux por conta (texto do /menu)",
    "{k}": "preço por 1.000 Robux mostrado no menu (texto do /menu)",
    "{taxa}": "taxa do PIX (texto do /menu)",
    "{data}": "data de hoje (dd/mm/aaaa)",
    "{hora}": "hora agora (hh:mm)",
    "{e:nome}": "emoji do bot, ex.: {e:loja_ok} {e:loja_robux} {e:plus_raio}",
    "\\n": "quebra de linha",
}

# ---------------------------------------------------------------- saldo

SALDO_PADRAO = {
    "pagar_com_saldo": True,     # botão "Pagar com saldo" no carrinho
    "deposito_minimo": 100,      # centavos
    "deposito_maximo": 500000,
}


# ---------------------------------------------------------------- /menu
# O botão "Pegar o bot grátis" e o link do GitHub ficam fixos. O resto do menu muda no /painel.

BOTOES_MENU = {
    "comprar": "Comprar Robux",
    "calcular": "Calcular preço",
    "pedidos": "Meus pedidos",
    "saldo": "Saldo",
}
LINK_FIXO = "https://github.com/smoking105/smoking-sender-releases"


def _padrao() -> dict:
    return {
        "menu": {"imagem": "padrao", "botoes": {}},
        "cores": {},
        "temas": dict(TEMA_PADRAO),
        "temas_custom": {},
        "mensagens": {},
        "saldo": dict(SALDO_PADRAO),
        "servidores": {},
    }


def _ler() -> dict:
    global _cache
    if _cache is None:
        dados = _padrao()
        try:
            bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
            if isinstance(bruto, dict):
                for chave, valor in bruto.items():
                    if chave in dados and isinstance(valor, type(dados[chave])):
                        dados[chave] = valor
        except (OSError, ValueError):
            pass
        dados["saldo"] = {**SALDO_PADRAO, **dados["saldo"]}
        dados["temas"] = {**TEMA_PADRAO, **dados["temas"]}
        dados["menu"] = {"imagem": "padrao", "botoes": {}, **dados["menu"]}
        _cache = dados
    return _cache


def _gravar() -> None:
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    temporario = ARQUIVO.with_suffix(".tmp")
    temporario.write_text(json.dumps(_ler(), ensure_ascii=False, indent=2), encoding="utf-8")
    temporario.replace(ARQUIVO)


def menu_imagem() -> str:
    """'padrao' (banner do bot), 'nenhuma' ou um link https de imagem."""
    with _trava:
        valor = str(_ler()["menu"].get("imagem") or "padrao")
    return valor if valor in ("padrao", "nenhuma") or valor.startswith("https://") else "padrao"


def mudar_menu_imagem(valor: str) -> str:
    texto = str(valor or "").strip()
    escolha = texto.casefold()
    if escolha in ("", "padrao", "padrão"):
        texto = "padrao"
    elif escolha in ("nenhuma", "sem", "sem imagem"):
        texto = "nenhuma"
    elif not re.fullmatch(r"https://\S+", texto) or len(texto) > 500:
        raise ValueError("Use um link https da imagem, 'padrao' para o banner do bot ou 'nenhuma'.")
    with _trava:
        _ler()["menu"]["imagem"] = texto
        _gravar()
    return texto


def botao_menu(chave: str) -> str:
    """Texto do botão. '' = botão escondido (Comprar Robux nunca some)."""
    with _trava:
        botoes = _ler()["menu"].get("botoes") or {}
    if chave not in botoes:
        return BOTOES_MENU[chave]
    texto = str(botoes[chave]).strip()[:80]
    return texto or ("" if chave != "comprar" else BOTOES_MENU["comprar"])


def mudar_botoes_menu(novos: dict[str, str]) -> None:
    with _trava:
        dados = _ler()
        botoes = dict(dados["menu"].get("botoes") or {})
        for chave, texto in novos.items():
            if chave not in BOTOES_MENU:
                continue
            texto = str(texto or "").strip()[:80]
            if texto == BOTOES_MENU[chave]:
                botoes.pop(chave, None)
            else:
                botoes[chave] = texto
        dados["menu"]["botoes"] = botoes
        _gravar()


def topico_ligado() -> bool:
    """Comprar pelo /menu de um canal abre um tópico privado para o atendimento."""
    with _trava:
        return bool(_ler()["menu"].get("topico", True))


def mudar_topico(ligado: bool) -> None:
    with _trava:
        _ler()["menu"]["topico"] = bool(ligado)
        _gravar()


def menu_padrao() -> None:
    with _trava:
        dados = _ler()
        dados["menu"] = {"imagem": "padrao", "botoes": {}, "topico": dados["menu"].get("topico", True)}
        dados["mensagens"].pop("menu", None)
        _gravar()


def recarregar() -> None:
    global _cache
    with _trava:
        _cache = None


# ---------------------------------------------------------------- cores


def ler_hex(texto: str) -> int:
    """'#8B5CF6', '8b5cf6' ou '#abc' -> int. ValueError se não for cor."""
    limpo = str(texto or "").strip().lstrip("#")
    if re.fullmatch(r"[0-9a-fA-F]{3}", limpo):
        limpo = "".join(c * 2 for c in limpo)
    if not re.fullmatch(r"[0-9a-fA-F]{6}", limpo):
        raise ValueError(f"'{texto}' não é uma cor. Use o código hex, ex.: #8B5CF6.")
    return int(limpo, 16)


def hex_de(valor: int) -> str:
    return f"#{int(valor):06X}"


def cor(nome: str) -> int:
    with _trava:
        valor = _ler()["cores"].get(nome)
    return int(valor) if isinstance(valor, int) else CORES_PADRAO.get(nome, CORES_PADRAO["principal"])


def cores() -> dict[str, int]:
    return {nome: cor(nome) for nome in CORES_PADRAO}


def mudar_cores(novas: dict[str, str]) -> dict[str, int]:
    """{nome: '#hex' ou ''} -> grava. Vazio volta ao padrão."""
    convertidas = {}
    for nome, texto in novas.items():
        if nome not in CORES_PADRAO:
            continue
        convertidas[nome] = None if not str(texto or "").strip() else ler_hex(texto)
    with _trava:
        dados = _ler()
        for nome, valor in convertidas.items():
            if valor is None:
                dados["cores"].pop(nome, None)
            else:
                dados["cores"][nome] = valor
        _gravar()
    return cores()


def cores_padrao() -> None:
    with _trava:
        _ler()["cores"] = {}
        _gravar()


# ---------------------------------------------------------------- emojis


def _rgb(texto: str) -> tuple[int, int, int]:
    v = ler_hex(texto)
    return (v >> 16) & 255, (v >> 8) & 255, v & 255


def tema(grupo: str) -> str:
    with _trava:
        return str(_ler()["temas"].get(grupo) or TEMA_PADRAO[grupo])


def degrade(grupo: str) -> tuple[tuple, tuple]:
    """(paradas do degradê, brilho) do grupo 'loja' ou 'envio', no formato do imagens.py."""
    nome = tema(grupo)
    with _trava:
        custom = _ler()["temas_custom"].get(grupo)
    dados = custom if nome == "custom" and isinstance(custom, dict) else TEMAS.get(nome, TEMAS[TEMA_PADRAO[grupo]])
    paradas = [_rgb(c) for c in dados["paradas"]]
    passos = dados.get("passos") or [i / max(1, len(paradas) - 1) for i in range(len(paradas))]
    brilho = (*_rgb(dados["brilho"]), float(dados.get("alfa", 0.7)))
    return tuple(zip(passos, paradas)), brilho


def mudar_tema(grupo: str, nome: str) -> None:
    if grupo not in TEMA_PADRAO:
        raise ValueError("Grupo de emojis desconhecido.")
    if nome != "custom" and nome not in TEMAS:
        raise ValueError("Tema desconhecido.")
    with _trava:
        dados = _ler()
        if nome == "custom" and grupo not in dados["temas_custom"]:
            raise ValueError("Crie as cores personalizadas primeiro.")
        dados["temas"][grupo] = nome
        _gravar()


def tema_personalizado(grupo: str, inicio: str, meio: str, fim: str) -> None:
    paradas = [hex_de(ler_hex(c)) for c in (inicio, meio, fim)]
    with _trava:
        dados = _ler()
        dados["temas_custom"][grupo] = {"nome": "Personalizado", "paradas": paradas, "brilho": paradas[1]}
        dados["temas"][grupo] = "custom"
        _gravar()


def nome_do_tema(grupo: str) -> str:
    nome = tema(grupo)
    if nome == "custom":
        with _trava:
            paradas = (_ler()["temas_custom"].get(grupo) or {}).get("paradas") or []
        return "Personalizado " + " → ".join(paradas)
    return TEMAS.get(nome, {}).get("nome", nome)


# ---------------------------------------------------------------- mensagens


def mensagem(chave: str) -> str:
    with _trava:
        texto = _ler()["mensagens"].get(chave)
    return str(texto) if isinstance(texto, str) and texto.strip() else MENSAGENS_PADRAO[chave]


def mensagem_mudada(chave: str) -> bool:
    with _trava:
        return bool(str(_ler()["mensagens"].get(chave) or "").strip())


def mudar_mensagem(chave: str, texto: str | None) -> None:
    if chave not in MENSAGENS_PADRAO:
        raise ValueError("Mensagem desconhecida.")
    with _trava:
        dados = _ler()
        if texto is None or not texto.strip():
            dados["mensagens"].pop(chave, None)
        else:
            dados["mensagens"][chave] = texto.strip()[:1800]
        _gravar()


def montar(chave_ou_texto: str, emoji=None, **valores) -> str:
    """Troca as variáveis. Variável sem valor some (não aparece '{x}' para o cliente).

    `emoji(nome)` devolve o emoji do bot para {e:nome}.
    """
    modelo = mensagem(chave_ou_texto) if chave_ou_texto in MENSAGENS_PADRAO else chave_ou_texto
    agora = time.localtime()
    base = {"data": time.strftime("%d/%m/%Y", agora), "hora": time.strftime("%H:%M", agora)}
    base.update({k: "" if v is None else str(v) for k, v in valores.items()})

    def trocar(achado: re.Match) -> str:
        nome = achado.group(1)
        if nome.startswith("e:"):
            if emoji is None:
                return ""
            try:
                return str(emoji(nome[2:]) or "")
            except Exception:  # noqa: BLE001 (emoji que não existe some)
                return ""
        return base.get(nome, achado.group(0) if nome not in VARIAVEIS_NOMES else "")

    texto = re.sub(r"\{([a-z_]+(?::[a-z_0-9]+)?)\}", trocar, modelo)
    return texto.replace("\\n", "\n")[:2000]


VARIAVEIS_NOMES = {v.strip("{}") for v in VARIAVEIS if v.startswith("{") and not v.startswith("{e:")}


# ---------------------------------------------------------------- saldo (opções)


def saldo_opcao(nome: str):
    with _trava:
        return _ler()["saldo"].get(nome, SALDO_PADRAO[nome])


def mudar_saldo_opcao(nome: str, valor) -> None:
    if nome not in SALDO_PADRAO:
        raise ValueError("Opção desconhecida.")
    with _trava:
        _ler()["saldo"][nome] = valor
        _gravar()


# ---------------------------------------------------------------- cargos por servidor


def servidor(guild_id: int) -> dict:
    """{"comprador": id ou 0, "faixas": [[centavos, cargo_id], ...], "so_maior": bool}"""
    with _trava:
        bruto = _ler()["servidores"].get(str(guild_id)) or {}
    faixas = []
    for par in bruto.get("faixas") or []:
        try:
            faixas.append([int(par[0]), int(par[1])])
        except (TypeError, ValueError, IndexError):
            continue
    faixas.sort()
    return {
        "comprador": int(bruto.get("comprador") or 0),
        "faixas": faixas,
        "so_maior": bool(bruto.get("so_maior", True)),
    }


def servidores() -> list[int]:
    with _trava:
        return [int(g) for g in _ler()["servidores"]]


def _gravar_servidor(guild_id: int, dados: dict) -> None:
    with _trava:
        _ler()["servidores"][str(guild_id)] = dados
        _gravar()


def mudar_comprador(guild_id: int, cargo_id: int) -> None:
    dados = servidor(guild_id)
    dados["comprador"] = int(cargo_id or 0)
    _gravar_servidor(guild_id, dados)


def adicionar_faixa(guild_id: int, centavos: int, cargo_id: int) -> None:
    if centavos <= 0:
        raise ValueError("O gasto mínimo precisa ser maior que zero.")
    dados = servidor(guild_id)
    dados["faixas"] = [f for f in dados["faixas"] if f[1] != cargo_id] + [[int(centavos), int(cargo_id)]]
    if len(dados["faixas"]) > 20:
        raise ValueError("No máximo 20 faixas por servidor.")
    dados["faixas"].sort()
    _gravar_servidor(guild_id, dados)


def remover_faixa(guild_id: int, cargo_id: int) -> None:
    dados = servidor(guild_id)
    dados["faixas"] = [f for f in dados["faixas"] if f[1] != int(cargo_id)]
    _gravar_servidor(guild_id, dados)


def mudar_so_maior(guild_id: int, ligado: bool) -> None:
    dados = servidor(guild_id)
    dados["so_maior"] = bool(ligado)
    _gravar_servidor(guild_id, dados)


def cargos_para(guild_id: int, gasto_centavos: int, compras: int) -> tuple[list[int], list[int]]:
    """(cargos que a pessoa deve ter, cargos de faixa que deve perder) neste servidor."""
    dados = servidor(guild_id)
    ter: list[int] = []
    if compras > 0 and dados["comprador"]:
        ter.append(dados["comprador"])
    alcancadas = [cargo for minimo, cargo in dados["faixas"] if gasto_centavos >= minimo]
    tirar: list[int] = []
    if dados["so_maior"] and alcancadas:
        ter.append(alcancadas[-1])
        tirar = [cargo for _m, cargo in dados["faixas"] if cargo != alcancadas[-1]]
    else:
        ter.extend(alcancadas)
    return ter, [c for c in tirar if c not in ter]
