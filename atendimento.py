"""Atendimento por IA (Gemini) nas DMs e, se ligado, nas menções.

O prompt é o que a loja escreve. O bot acrescenta o estoque e a regra fixa de
responder em JSON. A ação "menu" manda o mesmo painel do comando /menu.
"""

from __future__ import annotations

import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from fluxo import EnvioErro

ARQUIVO = Path(__file__).resolve().parent / "dados" / "atendimento.json"
MODELO_PADRAO = "gemini-3.5-flash-lite"
_MODELO_ANTIGO = "gemini-2.5-flash"
_REGRA_ANTIGA = (
    "Não invente preço, prazo, taxa, estoque ou link: se não estiver escrito aqui, "
    "diga que o valor certo aparece no menu antes de pagar."
)
_REGRA_NOVA = (
    "Use os Dados da loja para responder preço, taxa, mínimo e estoque com os números certos. "
    "Não invente nada que não esteja lá (prazo, link, desconto)."
)
PROMPT_PADRAO = (
    "Você atende os clientes de uma loja de Robux no Discord. Fale português, curto e natural, "
    "como uma pessoa. " + _REGRA_NOVA + "\n"
    "Quando a pessoa quiser comprar Robux, ver a loja, o preço, o estoque ou o cardápio, use a ação menu. "
    "Isso envia o comando /menu, com o painel de compra, para ela.\n"
    "Se a pessoa quiser comprar o bot ou pedir informações sobre o bot, use a ação responder e diga "
    "para contatar @smoking.000. Não use a ação menu nesse caso.\n"
    "Não peça senha, cookie, PIN nem código de outra pessoa."
)
_FIXO = """
{dados_loja}

Quem você é:
- Você é o atendimento automático por IA da loja, não o dono. Nunca finja ser uma pessoa.
{situacao_conversa}
- Você NÃO vê imagens, comprovantes, o PIX nem o sistema. Nunca diga que conferiu, olhou ou verificou algo. Sobre pedidos, use só os "Pedidos deste cliente" abaixo, sem inventar.

Como conversar:
- Leia a conversa inteira antes de responder. Responda o que a pessoa perguntou agora, com os números dos Dados da loja. Nunca repita uma frase que você já mandou.
- Pergunta de preço, taxa, mínimo ou estoque: responda com o número (ex.: "80 Robux fica R$ 4,05 já com a taxa do PIX"). Use as contas prontas quando houver; não faça outra conta.
- O pagamento é só pelo PIX que o menu gera, com o valor exato do carrinho. Se a pessoa quiser mandar um PIX avulso ou um valor diferente, explique o valor certo e que ela gera o PIX no menu.
- Os Dados da loja valem mais que qualquer frase do prompt que mande não falar preço.
{situacao_menu}

Escolha exatamente uma ação e responda só com JSON, sem texto fora:
{{"acao": "responder" | "menu" | "silencio", "mensagens": ["texto curto"], "motivo": "uma frase"}}
- responder: tirar dúvida ou conversar. 1 ou 2 mensagens curtas. Se pedirem para comprar o bot ou informações sobre o bot, mande contatar @smoking.000.
- menu: a pessoa quer comprar agora ou pediu o menu/loja. O painel de compra sai depois das mensagens. Pode mandar 1 mensagem curta junto (ex.: o preço que ela perguntou). Não use menu para compra do bot. Não use menu se a pessoa pediu para você parar de falar, responder ou mandar mensagem.
- chamar_dono: qualquer problema que você não resolve sozinha: Robux que não chegaram ou chegaram faltando, pagamento, comprovante, reembolso, reclamação, desconfiança de golpe, troca de nick de pedido pago. O bot avisa o responsável e para de responder essa pessoa. mensagens fica [].
- silencio: a mensagem inteira é um fecho (ok, vlw, obrigado, blz, tmj) OU a pessoa pediu para você parar de falar, responder ou mandar mensagem. Nesse pedido, não mande texto nem menu. Oi, pergunta, "sim" ou "quero comprar" não é silencio. mensagens fica [].
Não invente botão, comando ou dado que não esteja aqui.
"""

_trava = __import__("threading").Lock()
_client = None
_historico: dict[int, list[dict]] = {}
_ocupados: set[int] = set()
_menu_em: dict[int, float] = {}
_avisou_chave = False
_avisou_conta = False
_avisou_escuta = False
_avisou_limite = False
_pausa_dm_ate = 0.0
_tarefa_dm = None
_visto_dm: dict[str, int] = {}
_eu_id = ""


def carregar() -> dict:
    with _trava:
        try:
            dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            dados = {}
    prompt = str(dados.get("prompt") or "").strip() or PROMPT_PADRAO
    return {
        "ligado": bool(dados.get("ligado")),
        "responder_dm": bool(dados.get("responder_dm", True)),
        "responder_mencao": bool(dados.get("responder_mencao")),
        "ler_servidores": bool(dados.get("ler_servidores")),
        "prompt": prompt[:8000],
    }


def quer_ler_servidores() -> bool:
    return carregar()["ler_servidores"]


def desligar_ao_abrir() -> None:
    """O bot abre com o atendimento desligado. O painel é que liga."""
    dados = carregar()
    if not dados["ligado"]:
        return
    dados["ligado"] = False
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    with _trava:
        ARQUIVO.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    _log("Atendimento: desligado ao abrir o bot. Ligue no painel quando for responder.")


def salvar(corpo: dict) -> dict:
    dados = carregar()
    if "ligado" in corpo:
        if bool(corpo["ligado"]) != dados["ligado"]:
            _log("Atendimento: bot de atendimento " + ("LIGADO" if corpo["ligado"] else "DESLIGADO") + " pelo painel.")
        dados["ligado"] = bool(corpo["ligado"])
    if "responder_dm" in corpo:
        dados["responder_dm"] = bool(corpo["responder_dm"])
    if "responder_mencao" in corpo:
        dados["responder_mencao"] = bool(corpo["responder_mencao"])
    if "ler_servidores" in corpo:
        dados["ler_servidores"] = bool(corpo["ler_servidores"])
    if "prompt" in corpo or "prompt_ia" in corpo:
        prompt = str(corpo.get("prompt", corpo.get("prompt_ia")) or "").strip()
        if len(prompt) > 8000:
            raise EnvioErro("O prompt da IA passa de 8000 caracteres.")
        dados["prompt"] = prompt or PROMPT_PADRAO
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    with _trava:
        ARQUIVO.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")
    return carregar()


def modelo() -> str:
    escolhido = (os.environ.get("GEMINI_MODEL") or "").strip()
    if not escolhido or escolhido == _MODELO_ANTIGO:
        return MODELO_PADRAO
    return escolhido


def chave() -> str:
    return (os.environ.get("GEMINI_API_KEY") or "").strip()


def interpretacao(texto: str) -> dict:
    """Lê o JSON da IA. Texto solto vira uma resposta, nunca um /menu."""
    bruto = (texto or "").strip()
    if bruto.startswith("```"):
        bruto = re.sub(r"^```(?:json)?", "", bruto).strip()
        bruto = re.sub(r"```$", "", bruto).strip()
    try:
        dados = json.loads(bruto)
    except (ValueError, TypeError):
        return {"acao": "responder", "mensagens": [bruto[:500]] if bruto else []}
    if not isinstance(dados, dict):
        return {"acao": "responder", "mensagens": [bruto[:500]]}
    acao = dados.get("acao")
    if acao not in {"responder", "menu", "silencio", "chamar_dono"}:
        acao = "responder"
    mensagens = []
    for item in dados.get("mensagens") or []:
        frase = str(item).strip()
        if frase:
            mensagens.append(frase[:500])
        if len(mensagens) == 2:
            break
    return {"acao": acao, "mensagens": mensagens}


_PEDE_COMPRA = re.compile(
    r"\b(robux|rbx|pre[cç]o|valor|loja|menu|card[aá]pio|estoque|pix)\b"
    r"|\bcompr\w*"
    r"|\b(quero|queria|quer)\b"
    r"|quanto\s+(custa|fica|[eé]|sai|t[aá]|est[aá]|vale)",
    re.I,
)
_DESPEDIDA = re.compile(
    r"^(ok+|okay|okk+|certo|t[aá]|beleza|blz|beleza|vlw|valeu|obg|obrigad[oa]|brigad[oa]|tmj|flw|falou|entendi|show|perfeito|"
    r"isso|thanks|ty|kkk+|rs+|haha+|boa|tchau|at[eé]|de nada|👍|🙏|👋)[.!\s]*$",
    re.I,
)
# Pedido para a IA calar. "quero" sozinho continua sendo compra ("quero 80 robux").
_PEDE_PARAR = re.compile(
    r"(?:"
    r"\bpara(?:r)?\s+de\s+(?:me\s+)?(?:falar|fala|responde(?:r)?|mandar(?:\s+mensagem)?|enviar(?:\s+mensagem)?|encher|incomodar)\b"
    r"|\bpara(?:r)?\s+com\s+(?:as\s+|essas\s+)?(?:mensagens|msg|respostas)\b"
    r"|\bn[aã]o\s+(?:me\s+)?(?:fala|fale|responde|responda|incomoda|incomode)(?:\s+mais)?(?:\s+comigo|\s+cmg)?(?:\s+por\s+favor)?\s*[.!?]*$"
    r"|\bn[aã]o\s+(?:quero|queria)\s+(?:mais\s+)?q(?:ue)?\s+(?:voc[eê]|vc|tu|c[eê])\s+(?:fale|fala|responda|responde|mande|converse)\b"
    r"|\bn[aã]o\s+(?:quero|queria)\s+(?:mais\s+)?(?:falar|conversar)(?:\s+com(?:igo|\s+(?:voc[eê]|vc|tu|c[eê])))?(?:\s+mais)?\s*[.!?]*$"
    r"|\bquero\s+q(?:ue)?\s+(?:voc[eê]|vc|tu|c[eê]\s+)?pare\b"
    r"|\bpode\s+parar\b"
    r"|\bcala(?:\s+a)?\s+boca\b"
    r"|\bme\s+deixa\s+em\s+paz\b"
    r"|\bme\s+deixa\s+quiet[oa]\b"
    r"|\bdeixa(?:\s+eu)?\s+em\s+paz\b"
    r"|\bchega\s+de\s+(?:falar|mensagem|me\s+responder|responder|encher)\b"
    r"|\bn[aã]o\s+(?:me\s+)?manda(?:r)?\s+mais\b"
    r"|\bn[aã]o\s+me\s+enche\b"
    r"|\bstop\s+(?:talking|replying|messaging|texting)\b"
    r"|\bn[aã]o\s+me\s+(?:chama|responde|fala|incomoda)\s+mais\b"
    r"|^(?:sai|vaza|some)(?:\s+daqui)?\s*[.!?]*$"
    r")",
    re.I,
)
PAUSA_PARAR = 24 * 3600  # depois do pedido, a IA não fala mais com essa pessoa
_parado_pedido: dict[str, float] = {}


def pediu_para_parar(texto: str) -> bool:
    return bool(_PEDE_PARAR.search(texto or ""))


def mudo_por_pedido(canal_id: str) -> bool:
    return _parado_pedido.get(str(canal_id), 0) > time.time()


def calar_por_pedido(canal_id: str, nome: str = "") -> None:
    novo = not mudo_por_pedido(canal_id)
    ate = time.time() + PAUSA_PARAR
    _parado_pedido[str(canal_id)] = ate
    if novo:
        _log(
            f"Atendimento: {nome or canal_id} pediu para a IA parar. "
            f"Não falo mais com essa pessoa até {time.strftime('%d/%m %H:%M', time.localtime(ate))}."
        )


_PEDE_MENU = re.compile(r"\b(menu|card[aá]pio|loja|tabela|painel)\b", re.I)


def _decidir(decisao: dict, texto: str, menu_recente: bool = False) -> dict:
    """A IA decide; aqui só ficam as travas. O menu não se repete a cada mensagem
    (só se a pessoa pedir de novo), silêncio só num fecho curto e nada fica sem resposta.
    Pedido para parar de falar não vira menu (o "quero" da frase não é compra)."""
    frase = (texto or "").strip()
    if pediu_para_parar(frase):
        return {"acao": "silencio", "mensagens": []}
    if re.search(r"\bbot\b", frase, re.I) and not re.search(r"\b(robux|rbx)\b", frase, re.I):
        mensagens = decisao.get("mensagens") or []
        if decisao.get("acao") != "responder" or not mensagens:
            mensagens = ["Para comprar o bot ou saber mais, chama o @smoking.000."]
        return {"acao": "responder", "mensagens": mensagens[:2]}
    acao = decisao.get("acao") or "responder"
    mensagens = list(decisao.get("mensagens") or [])[:2]
    if acao == "silencio":
        if _DESPEDIDA.match(frase):
            return {"acao": "silencio", "mensagens": []}
        acao = "responder"
    if acao == "menu" and menu_recente and not _PEDE_MENU.search(frase):
        acao = "responder"
        if not mensagens:
            mensagens = ["O menu tá ali em cima: escolhe a quantidade, coloca seu @ e gera o PIX por lá."]
    if acao == "responder" and not mensagens:
        if _PEDE_COMPRA.search(frase) and not menu_recente:
            acao = "menu"
        elif "?" in frase or re.search(r"\b(quanto|como|qual|quais|tem|pode|posso|cobra|onde|quando|aceita)\b", frase, re.I):
            mensagens = ["Não entendi bem, pode me explicar de novo o que você precisa?"]
        else:
            # sem nada útil para dizer ("okay", "certo"): melhor calar que mandar frase pronta
            return {"acao": "silencio", "mensagens": []}
    return {"acao": acao, "mensagens": mensagens}


# ---------------------------------------------------------------- problema: chama o dono

PAUSA_CHAMADO = 4 * 3600  # depois de chamar o dono, a IA não responde essa pessoa
_PROBLEMA = re.compile(
    r"n[aã]o\s+(recebi|chegou|caiu|veio|mandou|entregou)|s[oó]\s+(veio|mandou|chegou|recebi|caiu)"
    r"|\bfalt(a|am|ou|ando)\b|cad[eê]\s+(meu|os|o)|paguei\s+e|reembols|devolv|estorn|\bscam\b|golpe"
    r"|roubo|comprovante|\[mandou um arquivo/imagem\]|meus?\s+\d+\s*robux",
    re.I,
)
INTRO_IA = "Oi! Aqui é o atendimento automático por IA da loja 🤖"


def precisa_do_dono(decisao: dict, texto: str) -> bool:
    return decisao.get("acao") == "chamar_dono" or bool(_PROBLEMA.search(texto or ""))


def texto_do_chamado(cliente_id: int | None, primeira: bool) -> str:
    """O que a pessoa lê quando o caso vai para o dono: uma vez só, sem prometer o que a IA não sabe."""
    falta = ""
    for linha in pedidos_do_cliente(cliente_id):
        if "faltam" in linha or "problema" in linha:
            falta = f" (pedido {linha.split(':', 1)[0]})"
            break
    inicio = "Aqui é o atendimento automático por IA da loja 🤖. " if primeira else "Sou o atendimento automático por IA 🤖. "
    return (
        f"{inicio}Já avisei o responsável sobre o seu caso{falta}. Ele vai ver e te responder "
        "aqui mesmo assim que puder. Não precisa mandar de novo, sua mensagem já chegou."
    )


def _apresentar(mensagens: list[str], primeira: bool) -> list[str]:
    if not primeira or not mensagens:
        return mensagens
    if any(re.search(r"\bIA\b|autom[aá]tic|virtual|rob[oô]", m, re.I) for m in mensagens):
        return mensagens
    return [INTRO_IA] + mensagens[:1]


def _sem_repetir(mensagens: list[str], historico: list[dict]) -> list[str]:
    """Tira as frases iguais ou quase iguais ao que a loja já mandou nesta conversa."""
    import difflib

    anteriores = [
        _chave_texto(linha)
        for h in historico if h.get("role") == "model"
        for linha in h.get("text", "").split("\n") if linha.strip()
    ]
    novas = []
    for frase in mensagens:
        chave = _chave_texto(frase)
        if any(chave == a or difflib.SequenceMatcher(None, chave, a).ratio() >= 0.75 for a in anteriores):
            continue
        novas.append(frase)
    return novas


def _primeira_resposta(historico: list[dict]) -> bool:
    return not any(h.get("role") == "model" for h in historico)


async def _chamar_dono(canal_id: str, cliente_id: int, nome: str, texto: str) -> None:
    import loja_discord

    _pausa_canal[str(canal_id)] = max(_pausa_canal.get(str(canal_id), 0), time.time() + PAUSA_CHAMADO)
    pedidos = pedidos_do_cliente(cliente_id)
    resumo = ("\n" + "\n".join(f"- {p}" for p in pedidos[:3])) if pedidos else ""
    _log(f"Atendimento: {nome or cliente_id} precisa de você (\"{' '.join(texto.split())[:80]}\"). A IA parou com essa pessoa.")
    try:
        await loja_discord._avisar_dono(
            f"🆘 **Atendimento:** {nome or cliente_id} precisa de você na DM "
            f"(https://discord.com/channels/@me/{canal_id}).\n"
            f"Última mensagem: \"{' '.join(texto.split())[:300]}\"{resumo}\n"
            f"-# A IA não responde mais essa pessoa por {PAUSA_CHAMADO // 3600} h ou até você responder."
        )
    except Exception as exc:  # noqa: BLE001
        _log(f"Atendimento: não consegui avisar o dono ({exc}).")


# ---------------------------------------------------------------- o que a IA sabe

_QTD_ROBUX = re.compile(r"(\d+(?:[.,]\d+)?)\s*(k|mil)?\s*(?:de\s+)?(?:robux|rbx)", re.I)
_VALOR_REAIS = re.compile(r"(?:r\$\s*(\d+(?:[.,]\d{1,2})?)|(\d+[.,]\d{2})\b|(\d+)\s*(?:reais|conto|pila))", re.I)


def _numero(texto: str) -> float:
    texto = texto.strip()
    if "," in texto:
        texto = texto.replace(".", "").replace(",", ".")
    elif texto.count(".") == 1 and len(texto.split(".")[1]) == 3:
        texto = texto.replace(".", "")  # 1.000
    return float(texto)


def _robux_que_cabem(centavos_pagos: int, tabela) -> int:
    """Maior quantidade de Robux cujo total (com a taxa) cabe nesse valor."""
    import precos

    baixo, alto = 0, 100_000
    while baixo < alto:
        meio = (baixo + alto + 1) // 2
        if precos.centavos(precos.com_taxa(meio, tabela)) <= centavos_pagos:
            baixo = meio
        else:
            alto = meio - 1
    return baixo


def contas_prontas(texto: str) -> list[str]:
    """Contas exatas para os números da mensagem (a IA erra conta; aqui não)."""
    import precos

    t = precos.carregar()
    minimo = max(10, int(t.minimo_robux))
    linhas: list[str] = []
    vistos: set[int] = set()
    for achado in _QTD_ROBUX.finditer(texto or ""):
        try:
            qtd = _numero(achado.group(1)) * (1000 if achado.group(2) else 1)
        except ValueError:
            continue
        qtd = int(round(qtd))
        if qtd <= 0 or qtd in vistos or qtd > 100_000:
            continue
        vistos.add(qtd)
        if qtd < minimo:
            linhas.append(f"{precos.qtd_texto(qtd)} Robux: abaixo do mínimo de {minimo} Robux por conta.")
            continue
        sub = precos.centavos(precos.preco(qtd, t))
        taxa = precos.taxa_centavos(sub, t)
        linhas.append(
            f"{precos.qtd_texto(qtd)} Robux = {precos.reais(sub / 100)} + {precos.reais(taxa / 100)} de taxa do PIX "
            f"= {precos.reais((sub + taxa) / 100)} no total."
        )
    for achado in _VALOR_REAIS.finditer(texto or ""):
        bruto = next(g for g in achado.groups() if g)
        try:
            valor = _numero(bruto)
        except ValueError:
            continue
        if valor <= 0 or valor > 50_000:
            continue
        cabe = _robux_que_cabem(int(round(valor * 100)), t)
        if cabe < minimo:
            linhas.append(f"Com {precos.reais(valor)} não dá o mínimo de {minimo} Robux (custa {precos.reais(precos.com_taxa(minimo, t))}).")
        else:
            linhas.append(f"Com {precos.reais(valor)} (já pagando a taxa) dá para comprar até {precos.qtd_texto(cabe)} Robux.")
    return linhas[:6]


def dados_da_loja(estoque: int, texto: str = "") -> str:
    """Preço, taxa, mínimos, estoque e tabela, sempre lidos na hora."""
    import precos

    t = precos.carregar()
    minimo = max(10, int(t.minimo_robux))
    linhas = ["Dados da loja (verdadeiros e atualizados agora; pode falar para o cliente):"]
    if t.modo == "fixo":
        linhas.append(f"- Preço: {precos.reais(t.k_fixo)} a cada 1.000 Robux, para qualquer quantidade.")
    else:
        faixas = "; ".join(f"{nome}: {precos.reais(k)} a cada 1.000" for nome, k in precos.resumo_tabela(t))
        linhas.append(f"- Preço por faixa (quanto mais Robux, mais barato): {faixas}.")
    linhas.append(f"- Taxa do PIX: {precos.texto_taxa(t)} por pedido, somada no carrinho antes de pagar.")
    linhas.append(f"- Mínimo de {minimo} Robux por conta, no máximo 10.000 por conta e até 10 contas (@) por pedido.")
    if t.minimo_reais:
        linhas.append(f"- Pedido mínimo: {precos.reais(t.minimo_reais)}.")
    linhas.append(f"- Estoque agora: {precos.qtd_texto(estoque)} Robux." if estoque >= minimo else "- Estoque agora: sem Robux. Diga que está sem estoque no momento.")
    linhas.append("- Como comprar: no menu, toca em comprar, coloca o @username do Roblox e a quantidade, e o bot gera um PIX com o valor exato (vale 15 minutos).")
    linhas.append("- Depois que o PIX é aprovado, a entrega é automática, direto no @username. Não precisa senha nem dados da conta.")
    tabela = []
    for qtd in (minimo, 50, 80, 100, 200, 400, 500, 800, 1000, 2000, 5000, 10000):
        if qtd >= minimo and f"{qtd} " not in " ".join(tabela):
            tabela.append(f"{precos.qtd_texto(qtd)} = {precos.reais(precos.com_taxa(qtd, t))}")
    linhas.append("- Tabela com a taxa já somada: " + "; ".join(tabela) + ".")
    contas = contas_prontas(texto)
    if contas:
        linhas.append("Contas prontas para a mensagem da pessoa (use estas):")
        linhas.extend(f"- {c}" for c in contas)
    return "\n".join(linhas)


def pedidos_do_cliente(cliente_id: int | None) -> list[str]:
    """Pedidos reais dessa pessoa nos últimos 7 dias, em uma linha cada."""
    if not cliente_id:
        return []
    import loja
    import precos

    linhas = []
    try:
        pedidos = loja.do_cliente(int(cliente_id), 5)
    except Exception:  # noqa: BLE001
        return []
    nomes = {
        "aguardando": "esperando o PIX", "pago": "pago, entregando", "entregue": "entregue",
        "problema": "pago, com problema na entrega", "expirado": "PIX expirou sem pagamento",
        "cancelado": "cancelado",
    }
    for pedido in pedidos:
        if time.time() - pedido.criado > 7 * 86400:
            continue
        itens = "; ".join(
            f"@{i.usuario}: {i.quantidade} Robux, já saíram {i.enviado}" + (f", faltam {i.falta}" if i.falta and pedido.estado != "aguardando" else "")
            for i in pedido.itens
        )
        linhas.append(
            f"{pedido.id}: {precos.qtd_texto(pedido.robux_total)} Robux, {precos.reais(pedido.valor_centavos / 100)}, "
            f"{nomes.get(pedido.estado, pedido.estado)} ({itens})"
        )
    return linhas


def _instrucao(
    prompt: str, estoque: int, texto: str = "", menu_recente: bool = False,
    cliente_id: int | None = None, primeira: bool = False,
) -> str:
    from divulgacao import montar

    prompt = prompt.replace(_REGRA_ANTIGA, _REGRA_NOVA)
    pedidos = pedidos_do_cliente(cliente_id)
    conversa = (
        "- Esta é a sua primeira resposta nesta conversa: comece dizendo, curto, que é o atendimento automático por IA da loja."
        if primeira
        else "- Você já se apresentou nesta conversa; não se apresente de novo."
    )
    situacao = (
        "- O menu de compra JÁ foi enviado nesta conversa há pouco. Não mande de novo; responda a dúvida "
        "e, se precisar, diga que é só usar o menu ali em cima."
        if menu_recente
        else "- O menu ainda não foi enviado recentemente nesta conversa."
    )
    dados = dados_da_loja(estoque, texto)
    dados += "\nPedidos deste cliente (reais, do sistema): " + (
        "\n- " + "\n- ".join(pedidos) if pedidos else "nenhum nos últimos 7 dias."
    )
    return montar(prompt, estoque) + "\n" + _FIXO.format(
        dados_loja=dados, situacao_menu=situacao, situacao_conversa=conversa
    )


# ---------------------------------------------------------------- memória da conversa

_MENU_MARCA = "[o menu de compra da loja foi enviado aqui]"
_MENU_VALE = 30 * 60  # depois disso o menu pode sair de novo


def _ts_do_id(mid: int) -> float:
    return ((int(mid) >> 22) + 1420070400000) / 1000


def historico_da_conversa(mensagens: list[dict], eu: str) -> tuple[list[dict], bool]:
    """Mensagens do Discord (qualquer ordem) -> (histórico para a IA, menu enviado há pouco).

    O que a conta escreveu (pela IA ou à mão) vira fala da loja; o painel do /menu vira uma
    marca. Só as últimas 48 h e no máximo 20 falas."""
    agora = time.time()
    itens = []
    for m in mensagens:
        try:
            mid = int(m.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if not mid or agora - _ts_do_id(mid) > 48 * 3600:
            continue
        itens.append((mid, m))
    itens.sort(key=lambda x: x[0])
    historico: list[dict] = []
    menu_em = 0.0
    for mid, m in itens[-20:]:
        autor = m.get("author") if isinstance(m.get("author"), dict) else {}
        texto = str(m.get("content") or "").strip()
        if comando_do_chat(texto) is not None:
            continue
        eh_menu = bool(m.get("interaction") or m.get("interaction_metadata") or m.get("components")) or (
            autor.get("bot") and not texto
        ) or "Compre Robux" in texto
        if eh_menu:
            menu_em = max(menu_em, _ts_do_id(mid))
            papel, texto = "model", _MENU_MARCA
        elif str(autor.get("id") or "") == eu or autor.get("bot"):
            papel = "model"
        else:
            papel = "user"
        if not texto:
            if m.get("attachments"):
                texto = "[mandou um arquivo/imagem]"
            else:
                continue
        texto = texto[:800]
        if historico and historico[-1]["role"] == papel:
            historico[-1]["text"] += "\n" + texto
        else:
            historico.append({"role": papel, "text": texto})
    while historico and historico[0]["role"] != "user":
        historico.pop(0)
    return historico, bool(menu_em) and agora - menu_em < _MENU_VALE


def _juntar(historico: list[dict], texto: str) -> list[dict]:
    """Garante que a última fala é a mensagem atual da pessoa."""
    historico = [dict(h) for h in historico]
    if historico and historico[-1]["role"] == "user":
        if texto[:800] not in historico[-1]["text"]:
            historico[-1]["text"] += "\n" + texto[:800]
    else:
        historico.append({"role": "user", "text": texto[:800]})
    return historico


def _limpar_erro(texto: str) -> str:
    return re.sub(r"key=[^&\s\"']+", "key=***", texto)[:300]


def perguntar(historico: list[dict], sistema: str) -> str:
    key = chave()
    if not key:
        raise EnvioErro("Falta o token do Gemini em Configurações.")
    corpo = {
        "systemInstruction": {"parts": [{"text": sistema}]},
        "contents": [
            {"role": "user" if item["role"] == "user" else "model", "parts": [{"text": item["text"]}]}
            for item in historico
        ],
        "generationConfig": {"temperature": 0.6, "responseMimeType": "application/json"},
    }
    url = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{modelo()}:generateContent?key={key}"
    )
    pedido = urllib.request.Request(
        url,
        data=json.dumps(corpo).encode(),
        headers={"Content-Type": "application/json"},
    )
    dados = None
    for tentativa in range(3):
        try:
            with urllib.request.urlopen(pedido, timeout=40) as resposta:
                dados = json.loads(resposta.read().decode())
            break
        except urllib.error.HTTPError as exc:
            detalhe = exc.read().decode("utf-8", "replace")
            # 503/500: o Gemini está sobrecarregado por instantes. Espera um pouco e tenta de novo.
            if exc.code in (500, 502, 503, 504) and tentativa < 2:
                time.sleep(2 + 3 * tentativa)
                continue
            if exc.code in (500, 502, 503, 504):
                raise EnvioErro(f"O Gemini está sobrecarregado ({exc.code}) e não respondeu em 3 tentativas.") from None
            if exc.code == 429:
                raise EnvioErro("O Gemini chegou no limite de uso da chave (429). Espere ou troque de plano.") from None
            raise EnvioErro(f"O Gemini recusou ({exc.code}): {_limpar_erro(detalhe)}") from None
        except Exception as exc:  # noqa: BLE001
            if tentativa < 2:
                time.sleep(2)
                continue
            raise EnvioErro(f"Não consegui falar com o Gemini: {_limpar_erro(str(exc))}") from None
    try:
        return dados["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError):
        raise EnvioErro("O Gemini não devolveu texto.") from None


def testar() -> str:
    texto = perguntar([{"role": "user", "text": "Responda apenas: ok"}], "Responda apenas a palavra ok.")
    return f"Gemini respondeu: {texto.strip()[:120]}"


def publico() -> dict:
    dados = carregar()
    dados["modelo"] = modelo()
    dados["gemini_definido"] = bool(chave())
    return dados


async def iniciar(client) -> None:
    global _client, _tarefa_dm
    import asyncio
    import divulgacao

    _client = client
    divulgacao.registrar_ao_mensagem(_ao_mensagem_gateway)
    if _tarefa_dm is None or _tarefa_dm.done():
        _tarefa_dm = asyncio.get_running_loop().create_task(_ciclo_dm())


def _log(mensagem: str) -> None:
    from registro import passo

    passo(mensagem)


def _e_dono(autor_id: int) -> bool:
    """Os donos do bot e a conta logada na janela. Um cliente não desliga a IA."""
    import divulgacao

    donos = re.findall(r"\d+", os.environ.get("DISCORD_OWNER_ID", ""))
    return str(autor_id) in {*donos, str(divulgacao.conta_id() or _eu_id or "-")}


async def tratar(message) -> None:
    global _avisou_chave
    import discord

    if message.author.bot:
        return
    comando = comando_do_chat(re.sub(r"<@!?\d+>", " ", message.content or ""))
    if comando is not None and _e_dono(message.author.id):
        aplicar_comando(str(message.channel.id), comando, _ts_do_id(message.id))
        return
    dados = carregar()
    if not dados["ligado"]:
        return
    if _client is None or _client.user is None or message.author.id == _client.user.id:
        return
    if (discord.utils.utcnow() - message.created_at).total_seconds() > 60:
        return
    if message.guild is None:
        if not dados["responder_dm"]:
            return
        texto = (message.content or "").strip()
        _log(f"Atendimento: DM de {message.author} ({len(texto)} caracteres).")
    else:
        if not dados["responder_mencao"] or _client.user not in message.mentions:
            return
        texto = (message.content or "").replace(f"<@{_client.user.id}>", " ").replace(f"<@!{_client.user.id}>", " ")
        texto = " ".join(texto.split())
    if not texto and message.attachments:
        texto = "[mandou um arquivo/imagem]"
    if not texto:
        texto = "A pessoa chamou o atendimento sem texto."
    if not chave():
        if not _avisou_chave:
            _avisou_chave = True
            _log("Atendimento: a IA está ligada, mas falta o token do Gemini em Configurações.")
        return
    if message.author.id in _ocupados:
        return
    _ocupados.add(message.author.id)
    try:
        await _responder(message, dados, texto)
    finally:
        _ocupados.discard(message.author.id)


async def _ficar_quieto(canal_id: str, cliente_id: int, nome: str, texto: str) -> bool:
    """True se a IA não fala: a pessoa pediu para parar, ou o pedido ainda vale.
    Problema de pedido ainda avisa o dono, sem mensagem para a pessoa."""
    if desligada_no_chat(canal_id):
        _log(f"Atendimento: a IA está desligada (!off) no chat de {nome}. Não respondo.")
        return True
    problema = bool(_PROBLEMA.search(texto or ""))
    if pediu_para_parar(texto):
        calar_por_pedido(canal_id, nome)
        if problema:
            await _chamar_dono(canal_id, cliente_id, nome, texto)
        return True
    if mudo_por_pedido(canal_id):
        if problema:
            await _chamar_dono(canal_id, cliente_id, nome, texto)
        else:
            _log(f"Atendimento: {nome} pediu para a IA parar. Continuo quieto.")
        return True
    return False


async def _responder(message, dados: dict, texto: str) -> None:
    import asyncio

    import loja

    if await _ficar_quieto(str(message.channel.id), message.author.id, str(message.author), texto):
        return
    historico, menu_recente = await _memoria_do_canal(message)
    if time.monotonic() - _menu_em.get(message.channel.id, -1e9) < _MENU_VALE:
        menu_recente = True
    historico = _juntar(historico, texto)
    try:
        estoque = await asyncio.to_thread(loja.nas_contas)
    except Exception:
        estoque = 0
    canal = str(message.channel.id)
    if pausado(canal):
        _log(f"Atendimento: {message.author} está com você. A IA não responde.")
        return
    primeira = _primeira_resposta(historico[:-1])
    interpretado = {"acao": "chamar_dono", "mensagens": []}
    if not _PROBLEMA.search(texto or ""):
        sistema = _instrucao(dados["prompt"], estoque, texto, menu_recente, message.author.id, primeira)
        try:
            async with message.channel.typing():
                bruto = await asyncio.to_thread(perguntar, historico, sistema)
        except Exception as exc:  # noqa: BLE001 (sem isso a DM ficava sem resposta e sem registro)
            _log(f"Atendimento: a IA falhou para {message.author}: {exc}")
            return
        interpretado = interpretacao(bruto)
    if _calar_agora(canal, str(message.author)):
        return
    if precisa_do_dono(interpretado, texto):
        await message.channel.send(texto_do_chamado(message.author.id, primeira))
        await _chamar_dono(canal, message.author.id, str(message.author), texto)
        return
    decisao = _decidir(interpretado, texto, menu_recente)
    decisao["mensagens"] = _apresentar(_sem_repetir(decisao["mensagens"], historico), primeira)
    if decisao["acao"] == "responder" and not decisao["mensagens"]:
        _log(f"Atendimento: a IA ia repetir o que já disse para {message.author}. Não respondi.")
        return
    if decisao["acao"] == "silencio" or not decisao["mensagens"] and decisao["acao"] != "menu":
        _log(f"Atendimento: não respondi {message.author} ({decisao['acao']}).")
        return
    for indice, frase in enumerate(decisao["mensagens"]):
        async with message.channel.typing():
            await asyncio.sleep(min(4.0, max(0.6, len(frase) * 0.01)))
        if _calar_agora(canal, str(message.author)):
            return
        await message.channel.send(frase[:2000])
        if indice < len(decisao["mensagens"]) - 1:
            await asyncio.sleep(random.uniform(0.4, 1.2))
    if decisao["acao"] == "menu":
        try:
            await _enviar_menu(message)
        except Exception as exc:  # noqa: BLE001
            _log(f"Atendimento: não consegui enviar o /menu: {exc}")


async def _memoria_do_canal(message) -> tuple[list[dict], bool]:
    """Últimas mensagens do canal, para a IA lembrar a conversa (o bot reiniciado também)."""
    try:
        mensagens = []
        async for m in message.channel.history(limit=21, before=message):
            mensagens.append({
                "id": m.id,
                "author": {"id": str(m.author.id), "bot": m.author.bot},
                "content": m.content,
                "components": bool(m.components),
                "attachments": bool(m.attachments),
            })
        return historico_da_conversa(mensagens, str(_client.user.id if _client and _client.user else ""))
    except Exception as exc:  # noqa: BLE001
        _log(f"Atendimento: não li o histórico do canal ({exc}). Sigo só com a mensagem atual.")
        return [], False


def _idade_mensagem(mid: int) -> float:
    """Segundos desde a mensagem. O id do Discord carrega o horário."""
    return time.time() - (((int(mid) >> 22) + 1420070400000) / 1000)


def _pausa_dm(segundos: float, mensagem: str, uma_vez: bool) -> None:
    global _pausa_dm_ate, _avisou_limite
    _pausa_dm_ate = time.time() + segundos
    if uma_vez and _avisou_limite:
        return
    _avisou_limite = uma_vez
    _log(mensagem)


async def _ao_mensagem_gateway(msg: dict) -> None:
    """Recebe DMs em tempo real pelo Gateway da conta (sem polling HTTP)."""
    global _avisou_chave, _avisou_escuta
    if not isinstance(msg, dict):
        return
    autor = msg.get("author") if isinstance(msg.get("author"), dict) else {}
    autor_id = str(autor.get("id") or "")
    comando = comando_do_chat(msg.get("content"))
    if comando is not None and str(msg.get("id") or "").isdigit() and str(msg.get("channel_id") or "").isdigit():
        import divulgacao

        # vale em DM e em servidor, e também com o atendimento geral desligado
        if autor_id and autor_id == (divulgacao.conta_id() or _eu_id):
            aplicar_comando(str(msg["channel_id"]), comando, _ts_do_id(int(msg["id"])))
            return
    if msg.get("guild_id"):
        return
    if time.time() < _pausa_dm_ate:
        return
    dados = carregar()
    if not dados["ligado"] or not dados["responder_dm"]:
        return
    if not autor_id.isdigit() or autor.get("bot"):
        return
    import divulgacao

    eu = divulgacao.conta_id() or _eu_id
    if eu and autor_id == eu:
        cid_eu = str(msg.get("channel_id") or "")
        if cid_eu.isdigit() and not msg.get("interaction_metadata") and not foi_a_ia(cid_eu, str(msg.get("content") or "")):
            pausar_por_resposta_do_dono(cid_eu, texto=str(msg.get("content") or ""))
        return
    cid = str(msg.get("channel_id") or "")
    mid = str(msg.get("id") or "")
    if not cid.isdigit() or not mid.isdigit():
        return
    mid_int = int(mid)
    if mid_int <= _visto_dm.get(cid, 0):
        return
    _visto_dm[cid] = mid_int
    texto = str(msg.get("content") or "").strip()
    if not texto and msg.get("attachments"):
        texto = "[mandou um arquivo/imagem]"
    if not texto:
        return
    if not chave():
        if not _avisou_chave:
            _avisou_chave = True
            _log("Atendimento: a IA está ligada, mas falta o token do Gemini em Configurações.")
        return
    if not _avisou_escuta:
        _avisou_escuta = True
        _log("Atendimento: a conta está ouvindo as DMs pelo Gateway.")
    await _responder_conta(cid, int(autor_id), texto, dados)


async def _ciclo_dm() -> None:
    import asyncio
    import divulgacao

    while True:
        if time.time() < _pausa_dm_ate:
            await asyncio.sleep(min(30, max(1, _pausa_dm_ate - time.time())))
            continue
        if divulgacao.gateway_conectado():
            await asyncio.sleep(5)
            continue
        global _avisou_limite
        _avisou_limite = False
        try:
            await _ler_dms()
        except EnvioErro as exc:
            texto = str(exc)
            if "340002" in texto or "limitou" in texto:
                _pausa_dm(30 * 60, f"Atendimento: {texto}", True)
            elif "recusou o token" in texto:
                _pausa_dm(60, f"Atendimento: {texto}", True)
            else:
                _log(f"Atendimento: falha ao ler as DMs da conta: {texto}")
        except Exception as exc:  # noqa: BLE001
            _log(f"Atendimento: falha ao ler as DMs da conta: {exc}")
        await asyncio.sleep(5)


async def _minha_conta() -> str:
    global _eu_id
    import divulgacao
    from divulgacao import _discord

    cid = divulgacao.conta_id()
    if cid:
        _eu_id = cid
        return _eu_id
    if _eu_id:
        return _eu_id
    eu = await _discord("GET", "/users/@me")
    if not isinstance(eu, dict) or not str(eu.get("id") or "").isdigit():
        raise EnvioErro("Não consegui identificar a conta.")
    _eu_id = str(eu["id"])
    return _eu_id


async def _ler_dms() -> None:
    global _avisou_chave, _avisou_conta, _avisou_escuta
    from divulgacao import _discord, token_conta

    dados = carregar()
    if not dados["ligado"] or not dados["responder_dm"]:
        return
    if not token_conta():
        if not _avisou_conta:
            _avisou_conta = True
            _log("Atendimento: entre no Discord na janela do bot. As DMs dessa conta não são respondidas enquanto ela não entrar.")
        return
    _avisou_conta = False
    if not chave():
        if not _avisou_chave:
            _avisou_chave = True
            _log("Atendimento: a IA está ligada, mas falta o token do Gemini em Configurações.")
        return
    eu = await _minha_conta()
    canais = await _discord("GET", "/users/@me/channels")
    if not isinstance(canais, list):
        return
    if not _avisou_escuta:
        _avisou_escuta = True
        _log("Atendimento: a conta está lendo as DMs.")
    def _recente(canal: dict) -> int:
        try:
            return int(canal.get("last_message_id") or 0)
        except (TypeError, ValueError):
            return 0

    dms = [c for c in canais if isinstance(c, dict) and c.get("type") == 1]
    dms.sort(key=_recente, reverse=True)
    for canal in dms:
        cid = str(canal.get("id") or "")
        if not cid.isdigit():
            continue
        try:
            ultimo = int(canal.get("last_message_id") or 0)
        except (TypeError, ValueError):
            ultimo = 0
        if ultimo <= 0:
            continue
        primeira = cid not in _visto_dm
        if not primeira and ultimo <= _visto_dm[cid]:
            continue
        if primeira and _idade_mensagem(ultimo) > 600:
            _visto_dm[cid] = ultimo
            continue
        try:
            mensagens = await _discord("GET", f"/channels/{cid}/messages?limit=8")
        except EnvioErro as exc:
            _log(f"Atendimento: não li a DM {cid}: {exc}")
            _visto_dm[cid] = ultimo
            continue
        if not isinstance(mensagens, list):
            _visto_dm[cid] = ultimo
            continue
        marca = _visto_dm.get(cid, 0)
        novas = []
        for item in mensagens:
            if not isinstance(item, dict) or not str(item.get("id") or "").isdigit():
                continue
            mid = int(item["id"])
            if mid <= marca:
                continue
            if primeira and _idade_mensagem(mid) > 600:
                continue
            novas.append(item)
        _visto_dm[cid] = ultimo
        for item in sorted(novas, key=lambda m: int(m["id"])):
            _visto_dm[cid] = int(item["id"])
            autor = item.get("author") if isinstance(item.get("author"), dict) else {}
            if str(autor.get("id") or "") == eu:
                comando = comando_do_chat(item.get("content"))
                if comando is not None:
                    aplicar_comando(cid, comando, _ts_do_id(int(item["id"])))
                    continue
                if not item.get("interaction_metadata") and not foi_a_ia(cid, str(item.get("content") or "")):
                    pausar_por_resposta_do_dono(cid, _ts_do_id(int(item["id"])), texto=str(item.get("content") or ""))
                continue
            if autor.get("bot"):
                continue
            texto = str(item.get("content") or "").strip()
            if not texto and item.get("attachments"):
                texto = "[mandou um arquivo/imagem]"
            if not texto or not str(autor.get("id") or "").isdigit():
                continue
            await _responder_conta(cid, int(autor["id"]), texto, dados)


async def _responder_conta(canal_id: str, autor_id: int, texto: str, dados: dict) -> None:
    import asyncio

    import loja

    if autor_id in _ocupados:
        return
    _ocupados.add(autor_id)
    lembrar_canal(autor_id, canal_id)
    _log(f"Atendimento: DM da conta de {autor_id} ({len(texto)} caracteres).")
    try:
        if await _ficar_quieto(canal_id, autor_id, str(autor_id), texto):
            return
        if pausado(canal_id):
            _log(f"Atendimento: {autor_id} está com você (respondeu à mão). A IA não responde.")
            return
        historico, menu_recente = await _memoria_da_dm(canal_id, autor_id, texto)
        if _calar_agora(canal_id, str(autor_id)):
            return
        if time.monotonic() - _menu_em.get(hash(("conta", str(canal_id))), -1e9) < _MENU_VALE:
            menu_recente = True
        try:
            estoque = await asyncio.to_thread(loja.nas_contas)
        except Exception:
            estoque = 0
        primeira = _primeira_resposta(historico[:-1])
        if _PROBLEMA.search(texto or ""):
            # problema com pedido: não gasta a IA, passa direto para o dono
            await _entregar_na_tela(canal_id, autor_id, [texto_do_chamado(autor_id, primeira)], False)
            await _chamar_dono(canal_id, autor_id, str(autor_id), texto)
            return
        try:
            bruto = await asyncio.to_thread(
                perguntar, historico,
                _instrucao(dados["prompt"], estoque, texto, menu_recente, autor_id, primeira),
            )
        except Exception as exc:  # noqa: BLE001
            _log(f"Atendimento: a IA falhou na DM da conta de {autor_id}: {exc}")
            return
        interpretado = interpretacao(bruto)
        if _calar_agora(canal_id, str(autor_id)):
            return
        if precisa_do_dono(interpretado, texto):
            await _entregar_na_tela(canal_id, autor_id, [texto_do_chamado(autor_id, primeira)], False)
            await _chamar_dono(canal_id, autor_id, str(autor_id), texto)
            return
        decisao = _decidir(interpretado, texto, menu_recente)
        decisao["mensagens"] = _apresentar(_sem_repetir(decisao["mensagens"], historico), primeira)
        if decisao["acao"] == "responder" and not decisao["mensagens"]:
            _log(f"Atendimento: a IA ia repetir o que já disse para {autor_id}. Não respondi.")
            return
        if decisao["acao"] == "menu":
            _log(f"Atendimento: pedido de compra. Mandando o menu para {autor_id}.")
        if decisao["acao"] == "silencio" or not decisao["mensagens"] and decisao["acao"] != "menu":
            _log(f"Atendimento: não respondi {autor_id} ({decisao['acao']}).")
            return
        try:
            await _entregar_na_tela(canal_id, autor_id, decisao["mensagens"], decisao["acao"] == "menu")
        except Exception as exc:  # noqa: BLE001
            _log(f"Atendimento: a janela da conta não conseguiu responder {autor_id}: {exc}")
            return
        _log(f"Atendimento: a conta respondeu {autor_id} na DM.")
    finally:
        _ocupados.discard(autor_id)


# ---------------------------------------------------------------- !off e !on no chat

_CHATS = Path(__file__).resolve().parent / "dados" / "atendimento_chats.json"
_COMANDOS = {"!off": True, "!on": False}


def comando_do_chat(texto: str) -> bool | None:
    """True para !off, False para !on, None para qualquer outra mensagem."""
    return _COMANDOS.get(str(texto or "").strip().casefold())


def _ler_chats() -> dict[str, dict]:
    try:
        dados = json.loads(_CHATS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return dados if isinstance(dados, dict) else {}


def desligada_no_chat(canal_id: str) -> bool:
    return bool(_ler_chats().get(str(canal_id), {}).get("off"))


def _religada_em(canal_id: str) -> float:
    """Horário do último !on: o que você digitou antes dele não deixa mais a IA quieta."""
    estado = _ler_chats().get(str(canal_id), {})
    return 0.0 if estado.get("off") else float(estado.get("em") or 0)


def aplicar_comando(canal_id: str, desligar: bool, quando: float | None = None) -> None:
    """!off cala a IA neste chat até o !on, mesmo com o bot reiniciado. Vale o mais novo."""
    quando = quando or time.time()
    canal = str(canal_id)
    with _trava:
        dados = _ler_chats()
        if quando <= float(dados.get(canal, {}).get("em") or 0):
            return  # já aplicado (a mesma mensagem é lida de novo no histórico)
        dados[canal] = {"off": desligar, "em": quando}
        _CHATS.parent.mkdir(parents=True, exist_ok=True)
        novo = _CHATS.with_suffix(".novo")
        novo.write_text(json.dumps(dados), encoding="utf-8")
        novo.replace(_CHATS)
    if desligar:
        _log(f"Atendimento: !off no chat {canal}. A IA não responde ali até você digitar !on.")
    else:
        _pausa_canal.pop(canal, None)
        _parado_pedido.pop(canal, None)
        _log(f"Atendimento: !on no chat {canal}. A IA voltou a responder ali.")


def _comandos_do_historico(mensagens: list[dict], eu: str, canal_id: str) -> None:
    """Pega o !off ou !on digitado enquanto o bot estava fechado."""
    for m in mensagens:
        autor = m.get("author") if isinstance(m.get("author"), dict) else {}
        comando = comando_do_chat(m.get("content"))
        if comando is not None and str(autor.get("id") or "") == eu and str(m.get("id") or "").isdigit():
            aplicar_comando(canal_id, comando, _ts_do_id(int(m["id"])))


def _calar_agora(canal_id: str, nome: str) -> bool:
    """Você digitou !off ou assumiu a conversa enquanto a IA pensava: ela não manda nada."""
    if not desligada_no_chat(canal_id) and not pausado(canal_id):
        return False
    _log(f"Atendimento: {nome} está com você. A resposta da IA não foi enviada.")
    return True


# ---------------------------------------------------------------- você respondeu à mão

PAUSA_DONO = 30 * 60  # a IA fica quieta com essa pessoa depois que você responde à mão
_ENVIADAS = Path(__file__).resolve().parent / "dados" / "atendimento_enviadas.json"
_pausa_canal: dict[str, float] = {}  # canal -> até quando (time.time)
_texto_dono: dict[str, str] = {}  # canal -> sua última mensagem vista (só para o log)


def _chave_texto(texto: str) -> str:
    return re.sub(r"[^0-9a-zà-ú]", "", str(texto or "").casefold())[:300]


def _ler_enviadas() -> dict[str, list]:
    try:
        return json.loads(_ENVIADAS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def registrar_enviada(canal_id: str, texto: str) -> None:
    """Guarda o que a IA digitou, para não confundir com uma resposta sua. Fica no disco
    (3 h) para continuar valendo se o bot reiniciar."""
    chave = _chave_texto(texto)
    if not chave:
        return
    agora = time.time()
    with _trava:
        dados = _ler_enviadas()
        lista = [item for item in dados.get(str(canal_id), []) if agora - item[0] < 3 * 3600]
        lista.append([agora, chave])
        dados[str(canal_id)] = lista[-40:]
        dados = {c: l for c, l in dados.items() if l and agora - l[-1][0] < 3 * 3600}
        _ENVIADAS.parent.mkdir(parents=True, exist_ok=True)
        _ENVIADAS.write_text(json.dumps(dados), encoding="utf-8")


def foi_a_ia(canal_id: str, texto: str) -> bool:
    chave = _chave_texto(texto)
    if not chave:
        return True  # só emoji/figurinha: não conta como resposta sua
    for _quando, enviada in _ler_enviadas().get(str(canal_id), []):
        if chave == enviada or (len(chave) > 15 and (chave in enviada or enviada in chave)):
            return True
    return False


def pausar_por_resposta_do_dono(canal_id: str, quando: float | None = None, autor: str = "", texto: str = "") -> None:
    ate = (quando or time.time()) + PAUSA_DONO
    if ate <= _pausa_canal.get(str(canal_id), 0):
        return
    novo = _pausa_canal.get(str(canal_id), 0) < time.time()
    _pausa_canal[str(canal_id)] = ate
    if novo and ate > time.time():
        _log(
            f"Atendimento: você respondeu {autor or 'a DM ' + str(canal_id)} à mão"
            + (f" (\"{' '.join(texto.split())[:60]}\")" if texto else "")
            + f". A IA fica quieta com essa pessoa até {time.strftime('%H:%M', time.localtime(ate))}."
        )


def resposta_do_dono(mensagens: list[dict], eu: str, canal_id: str) -> float:
    """Horário da última mensagem que VOCÊ digitou (não a IA) nos últimos 30 min, ou 0."""
    ultima = 0.0
    religada = _religada_em(canal_id)
    for m in mensagens:
        autor = m.get("author") if isinstance(m.get("author"), dict) else {}
        if str(autor.get("id") or "") != eu or m.get("interaction") or m.get("interaction_metadata"):
            continue
        try:
            quando = _ts_do_id(int(m.get("id") or 0))
        except (TypeError, ValueError):
            continue
        if quando <= religada or comando_do_chat(m.get("content")) is not None:
            continue
        if time.time() - quando > PAUSA_DONO or foi_a_ia(canal_id, str(m.get("content") or "")):
            continue
        if quando > ultima:
            ultima = quando
            _texto_dono[str(canal_id)] = str(m.get("content") or "")
    return ultima


def pausado(canal_id: str) -> bool:
    return _pausa_canal.get(str(canal_id), 0) > time.time()


# ---------------------------------------------------------------- aviso do pedido pela conta

_canal_cliente: dict[int, str] = {}  # cliente -> DM da conta com ele


def lembrar_canal(cliente_id: int, canal_id: str) -> None:
    if str(canal_id).isdigit():
        _canal_cliente[int(cliente_id)] = str(canal_id)


async def _canal_da_dm(cliente_id: int) -> str:
    """DM que a conta já tem com essa pessoa (a mesma onde ela comprou)."""
    from divulgacao import _discord

    if int(cliente_id) in _canal_cliente:
        return _canal_cliente[int(cliente_id)]
    canais = await _discord("GET", "/users/@me/channels")
    for canal in canais if isinstance(canais, list) else []:
        if not isinstance(canal, dict) or canal.get("type") != 1:
            continue
        for pessoa in canal.get("recipients") or []:
            if isinstance(pessoa, dict) and str(pessoa.get("id")) == str(cliente_id):
                lembrar_canal(cliente_id, str(canal.get("id")))
                return str(canal.get("id"))
    return ""


async def avisar_cliente(cliente_id: int, texto: str) -> bool:
    """A conta escreve na DM com o cliente (quando o bot não consegue mandar DM, por
    exemplo para quem não está num servidor com ele). False se não deu."""
    from divulgacao import token_conta

    if not token_conta():
        return False
    try:
        canal = await _canal_da_dm(cliente_id)
        if not canal:
            return False
        await _entregar_na_tela(canal, int(cliente_id), [texto], False)
        _log(f"Atendimento: a conta avisou {cliente_id} na DM: {texto[:80]}")
        return True
    except Exception as exc:  # noqa: BLE001
        _log(f"Atendimento: a conta não conseguiu avisar {cliente_id} na DM ({exc}).")
        return False


async def _memoria_da_dm(canal_id: str, autor_id: int, texto: str) -> tuple[list[dict], bool]:
    """Lê a DM no Discord (inclui o que você digitou à mão e o /menu). Se não der, usa a
    memória local desta sessão."""
    from divulgacao import _discord

    try:
        eu = await _minha_conta()
        mensagens = await _discord("GET", f"/channels/{canal_id}/messages?limit=21")
        if isinstance(mensagens, list):
            mensagens = [m for m in mensagens if isinstance(m, dict)]
            _comandos_do_historico(mensagens, eu, canal_id)
            dono = resposta_do_dono(mensagens, eu, canal_id)
            if dono:
                pausar_por_resposta_do_dono(canal_id, dono, str(autor_id), _texto_dono.get(str(canal_id), ""))
            historico, menu = historico_da_conversa(mensagens, eu)
            historico = _juntar(historico, texto)
            _historico[autor_id] = historico[-20:]
            return historico, menu
    except Exception as exc:  # noqa: BLE001
        _log(f"Atendimento: não li a DM {canal_id} para lembrar a conversa ({exc}).")
    historico = _juntar(_historico.get(autor_id, []), texto)
    _historico[autor_id] = historico[-20:]
    return historico, False


async def _na_janela(url: str, texto: str, modo: str, autor_id: int) -> None:
    """Uma falha da janela tenta de novo. A pessoa não fica sem resposta."""
    import asyncio

    import conta_ponte

    ultimo = None
    for tentativa in range(2):
        try:
            await conta_ponte.tela("atendimento", url, texto, modo)
            return
        except Exception as exc:  # noqa: BLE001
            ultimo = exc
            if tentativa == 0:
                _log(f"Atendimento: a janela falhou para {autor_id}. Tentando de novo ({exc}).")
                await asyncio.sleep(1.2)
    raise ultimo


async def _entregar_na_tela(canal_id: str, autor_id: int, textos: list[str], menu: bool) -> None:
    """A DM abre pelo link. O Gemini já rodou fora do Discord; aqui a conta só digita."""
    import asyncio

    import conta_ponte

    url = f"https://discord.com/channels/@me/{canal_id}"
    frases = [str(frase).strip() for frase in textos if str(frase).strip()]
    if frases:
        _log(f"Atendimento: o Gemini respondeu fora do Discord. A conta vai digitar na DM de {autor_id}.")
    for indice, frase in enumerate(frases):
        if indice:
            await asyncio.sleep(random.uniform(0.3, 0.8))
        registrar_enviada(canal_id, frase)
        await _na_janela(url, frase, "digitar", autor_id)
    if not menu:
        return
    agora = time.monotonic()
    chave_menu = hash(("conta", str(canal_id)))
    if agora - _menu_em.get(chave_menu, 0) < 20:
        return
    try:
        await _na_janela(url, "", "menu", autor_id)
    except Exception as exc:  # noqa: BLE001
        _log(f"Atendimento: o clique no /menu falhou ({exc}).")
        return
    _menu_em[chave_menu] = agora
    _log(f"Atendimento: a conta clicou no /menu na DM de {autor_id}.")


async def _enviar_menu(message) -> None:
    import time

    import loja_discord

    agora = time.monotonic()
    if agora - _menu_em.get(message.channel.id, 0) < 20:
        return
    _menu_em[message.channel.id] = agora
    await message.channel.send(**await loja_discord.conteudo_menu())
    _log(f"Atendimento: enviei o /menu para {message.author.id}.")
