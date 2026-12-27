"""Painel do Smoking Sender: página local (só neste PC) para ver e controlar tudo.

Abre em http://127.0.0.1:8787. Sobe junto com o bot (bot.py) e usa a mesma fila de
envios; também roda sozinho com `python painel.py`.

Segurança:
- escuta só em 127.0.0.1 e recusa qualquer Host que não seja este PC;
- toda chamada da API exige o token gerado ao abrir o painel (outra página aberta no
  navegador não consegue usar a API);
- os cookies nunca saem do servidor: o navegador só vê o final mascarado.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import sys
import time
import urllib.request
import webbrowser
from urllib.parse import quote
from datetime import datetime
from pathlib import Path

from aiohttp import web

import entrega_api
from fluxo import ENVIO_MINIMO, EnvioErro, ler_lista_envios, validar

def _pasta() -> Path:
    """No .exe, dados e .env ficam ao lado do programa. No código-fonte, nesta pasta."""
    if getattr(sys, "frozen", False) or "__compiled__" in globals():
        return Path(sys.argv[0]).resolve().parent
    return Path(__file__).resolve().parent


RAIZ = _pasta()
PASTA_WEB = RAIZ / "painel"
LOGS = RAIZ / "logs"
PORTA = int(os.environ.get("PAINEL_PORTA", "8787"))
TOKEN = secrets.token_urlsafe(24)
_sessoes: set[str] = set()
HOSTS_OK = {f"127.0.0.1:{PORTA}", f"localhost:{PORTA}"}
_FONTES_PAINEL = {
    "inter",
    "dm-sans",
    "plus-jakarta",
    "outfit",
    "manrope",
    "nunito",
    "sora",
    "poppins",
}

# ---------------------------------------------------------------- utilidades


def _erro(mensagem: str, status: int = 400) -> web.Response:
    return web.json_response({"erro": mensagem}, status=status)


def _http_json(url: str, corpo: dict | None = None, timeout: float = 15):
    dados = json.dumps(corpo).encode() if corpo is not None else None
    pedido = urllib.request.Request(
        url, data=dados, headers={"Content-Type": "application/json"} if dados else {}
    )
    with urllib.request.urlopen(pedido, timeout=timeout) as resposta:
        return json.loads(resposta.read().decode("utf-8"))


def _conta(c: dict, ordem: int) -> dict:
    """A conta como o site mostra, com o motivo de não poder enviar."""
    pode = entrega_api.pode_enviar(c)
    robux, hoje = c.get("robux"), c.get("canSend")
    motivo = ""
    if c.get("invalida"):
        motivo = "Cookie inválido ou expirado"
    elif c.get("plus") is None:
        motivo = "O site ainda não leu"
    elif c.get("plus") is not True:
        motivo = "Sem Roblox Plus"
    elif robux is None or hoje is None:
        motivo = "Saldo ou limite indisponível"
    elif robux < ENVIO_MINIMO:
        motivo = f"Abaixo do mínimo ({ENVIO_MINIMO} Robux)"
    elif not pode:
        motivo = "Limite esgotado"
    return {
        "ordem": ordem, "nome": str(c.get("nick") or ""), "invalido": bool(c.get("invalida")),
        "foto": str(c.get("avatarUrl") or ""), "saldo": robux, "plus": c.get("plus") is True,
        "hoje": hoje, "mes": c.get("mensal"), "pode_enviar": pode, "motivo": motivo,
        "menor": bool(c.get("menor") or c.get("responsavel")), "responsavel": str(c.get("responsavel") or ""),
    }


def _consultar_contas(forcar: bool = False) -> dict:
    """Contas, saldo e taxas lidos do Smoking Delivery. Sem chave ou sem resposta, diz o motivo."""
    import contas_locais

    locais = len(contas_locais.pendentes())
    vazio = {"contas": [], "total_disponivel": 0, "total_saldo": 0, "prontas": 0, "plus": 0, "invalidas": 0,
             "atualizado": 0, "locais": locais, "delivery": {"configurado": entrega_api.configurado(), "erro": ""}}
    if not entrega_api.configurado():
        return vazio
    if forcar:
        entrega_api.esquecer()
    try:
        bruto = entrega_api.situacao_contas()
        disponivel = entrega_api.estoque()
        saldo = entrega_api.saldo_guardado()
    except EnvioErro as exc:
        vazio["delivery"]["erro"] = str(exc)
        return vazio
    lista = [_conta(c, i) for i, c in enumerate(bruto.get("accounts") or [], 1)]
    return {
        "contas": lista,
        "total_disponivel": disponivel,
        "total_saldo": sum(c["saldo"] or 0 for c in lista),
        "prontas": sum(1 for c in lista if c["pode_enviar"]),
        "plus": sum(1 for c in lista if c["plus"]),
        "invalidas": sum(1 for c in lista if c["invalido"]),
        "atualizado": time.time(),
        "locais": locais,
        "delivery": {
            "configurado": True, "erro": "", "prioridade": entrega_api.prioritaria(),
            "saldo": saldo.get("balanceCents"), "taxa": saldo.get("feeCents"),
            "taxa_prioridade": saldo.get("priorityFeeCents"),
        },
    }


def _envios_recentes(limite: int = 60) -> list[dict]:
    arquivo = LOGS / "envios.jsonl"
    if not arquivo.exists():
        return []
    linhas = arquivo.read_text(encoding="utf-8", errors="replace").splitlines()[-limite:]
    saida = []
    for linha in reversed(linhas):
        try:
            saida.append(json.loads(linha))
        except ValueError:
            continue
    return saida


def _enviados_hoje(envios: list[dict]) -> int:
    hoje = datetime.now().strftime("%Y-%m-%d")
    return sum(
        int(e.get("quantidade") or 0)
        for e in envios
        if e.get("enviado") and str(e.get("quando", "")).startswith(hoje)
    )


def _fila() -> dict:
    try:
        import bot

        return bot.estado_fila()
    except Exception:
        return {"atual": None, "esperando": [], "historico": []}


def _gravar_env(chave: str, valor: str) -> None:
    arquivo = RAIZ / ".env"
    linhas = arquivo.read_text(encoding="utf-8").splitlines() if arquivo.exists() else []
    feito = False
    for i, linha in enumerate(linhas):
        if linha.split("=", 1)[0].strip() == chave:
            linhas[i] = f"{chave}={valor}"
            feito = True
    if not feito:
        linhas.append(f"{chave}={valor}")
    arquivo.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    os.environ[chave] = valor
    if chave == "DISCORD_OWNER_ID":
        modulo = sys.modules.get("bot")
        if modulo is not None:
            modulo.OWNER_ID = valor


# ---------------------------------------------------------------- proteção


def _host_tailscale(host: str) -> bool:
    import acesso_remoto

    return acesso_remoto.host_permitido(host)


@web.middleware
async def _protecao(request: web.Request, handler):
    if request.host not in HOSTS_OK and not await asyncio.to_thread(_host_tailscale, request.host):
        return web.Response(status=403, text="Painel só abre neste computador.")
    if request.path.startswith("/api/"):
        enviado = request.headers.get("X-Painel-Token") or request.query.get("t", "")
        if not secrets.compare_digest(enviado, TOKEN):
            return _erro("Token inválido. Recarregue a página.", 401)
        livre = request.path in ("/api/painel/cadeado", "/api/painel/desbloquear")
        if not livre:
            import seguranca

            if await asyncio.to_thread(seguranca.tem_pin):
                sessao = request.headers.get("X-Painel-Sessao") or request.query.get("s", "")
                if sessao not in _sessoes:
                    return web.json_response(
                        {"erro": "Painel bloqueado. Insira o PIN.", "bloqueado": True}, status=401)
    try:
        return await handler(request)
    except EnvioErro as exc:
        return _erro(str(exc))


# ---------------------------------------------------------------- páginas


async def pagina(_request: web.Request) -> web.Response:
    html = (PASTA_WEB / "index.html").read_text(encoding="utf-8")
    # versão no link: o navegador baixa de novo o app.js/estilo.css quando mudam
    for arq in ("app.js", "estilo.css"):
        versao = int((PASTA_WEB / arq).stat().st_mtime)
        html = html.replace(f"/static/{arq}\"", f"/static/{arq}?v={versao}\"")
    fonte = os.environ.get("PAINEL_FONTE", "").strip()
    if fonte not in _FONTES_PAINEL:
        fonte = "inter"
    html = html.replace("{{COR}}", os.environ.get("PAINEL_COR", "").strip())
    html = html.replace("{{FONTE}}", fonte)
    return web.Response(
        text=html.replace("{{TOKEN}}", TOKEN),
        content_type="text/html",
        headers={"Cache-Control": "no-store"},
    )


async def resumo(request: web.Request) -> web.Response:
    import seguranca

    dados = await asyncio.to_thread(_consultar_contas, request.query.get("forcar") == "1")
    envios = _envios_recentes(200)
    hoje = datetime.now().strftime("%Y-%m-%d")
    return web.json_response({
        **{k: v for k, v in dados.items() if k != "contas"},
        "tem_pin": seguranca.tem_pin(),
        "contas": len(dados["contas"]),
        "enviados_hoje": _enviados_hoje(envios),
        "envios_hoje": sum(1 for e in envios if e.get("enviado") and str(e.get("quando", "")).startswith(hoje)),
        "top": sorted(dados["contas"], key=lambda c: -c["pode_enviar"])[:6],
        "envios": envios[:8],
        "fila": _fila(),
        "minimo": ENVIO_MINIMO,
    })


async def contas(request: web.Request) -> web.Response:
    """`gerenciamento=1` pede ao site para ler de novo todas as contas."""
    aviso = ""
    if request.query.get("gerenciamento") == "1" or request.query.get("forcar") == "1":
        rota = "/tasks/plus/refresh-all" if request.query.get("gerenciamento") == "1" else "/tasks/plus/refresh"
        try:
            await asyncio.to_thread(entrega_api.chamar, "POST", rota, {})
        except EnvioErro as exc:
            aviso = str(exc)
        entrega_api.esquecer()
    return web.json_response({**await asyncio.to_thread(_consultar_contas), "aviso": aviso})


async def adicionar_conta(request: web.Request) -> web.Response:
    import contas_locais

    corpo = await request.json()
    brutos = corpo.get("cookies") if isinstance(corpo.get("cookies"), list) else [corpo.get("cookie")]
    cookies = contas_locais.separar("\n".join(str(b or "") for b in brutos))
    if not cookies:
        return _erro("Cole pelo menos um cookie .ROBLOSECURITY.")
    r = await asyncio.to_thread(contas_locais.mandar, cookies)
    if not r["entrou"]:
        return _erro(" ".join(r["motivos"]) or "Nenhum cookie entrou.")
    return web.json_response({"ok": True, **r})


async def enviar_contas_locais(_request: web.Request) -> web.Response:
    """O dono clicou e confirmou: as contas do cookies.txt vão para a conta dele no site."""
    import contas_locais

    return web.json_response({"ok": True, **await asyncio.to_thread(contas_locais.enviar_para_o_site)})


async def remover_conta(request: web.Request) -> web.Response:
    await asyncio.to_thread(
        entrega_api.chamar, "POST", "/tasks/plus/remove-account", {"nick": request.match_info["nome"]})
    entrega_api.esquecer()
    return web.json_response({"ok": True})


async def responsavel_definir(request: web.Request) -> web.Response:
    corpo = await request.json()
    r = await asyncio.to_thread(
        entrega_api.definir_responsavel, request.match_info["nome"], str(corpo.get("cookie") or ""))
    return web.json_response({"ok": True, "responsavel": str((r or {}).get("responsavel") or "")})


async def responsavel_remover(request: web.Request) -> web.Response:
    await asyncio.to_thread(entrega_api.remover_responsavel, request.match_info["nome"])
    return web.json_response({"ok": True})


async def entrar_com_senha(_request: web.Request) -> web.Response:
    """Abre o navegador na tela; quem digita usuário e senha é o dono, na página da Roblox."""
    import login_senha

    try:
        await asyncio.to_thread(login_senha.iniciar)
    except EnvioErro as exc:
        return _erro(str(exc), 409 if "uma conta por vez" in str(exc) else 400)
    return web.json_response(login_senha.estado())


async def entrar_com_senha_estado(_request: web.Request) -> web.Response:
    import login_senha

    return web.json_response(login_senha.estado())


async def entrar_com_senha_cancelar(_request: web.Request) -> web.Response:
    import login_senha

    login_senha.cancelar()
    return web.json_response(login_senha.estado())


def _mascara(valor: str) -> str:
    valor = (valor or "").strip()
    if len(valor) < 8:
        return ""
    return valor[:4] + "•" * 8 + valor[-4:]


def _segredo_novo(valor) -> str | None:
    texto = str(valor or "").strip()
    if not texto or "•" in texto:
        return None
    return texto


_cache_nomes = {"quando": 0.0, "chave": "", "dados": {"bot": "", "conta": "", "dono": ""}}


def _nome_discord(token: str, caminho: str, *, bot: bool) -> str:
    """Pega o nome de uma conta/bot no Discord. Token nunca entra em log nem no erro."""
    token = (token or "").strip()
    if not token:
        return ""
    if bot:
        headers = {"Authorization": "Bot " + token, "User-Agent": "SmokingSender"}
    else:
        import divulgacao

        headers = divulgacao.headers_cliente(token, incluir_content_type=False)
    pedido = urllib.request.Request("https://discord.com/api/v9" + caminho, headers=headers)
    try:
        with urllib.request.urlopen(pedido, timeout=10) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 (token errado, sem rede…): só não mostra o nome
        return ""
    return str(d.get("username") or d.get("global_name") or "")


def _normalizar_token_conta(token: str) -> str:
    texto = str(token or "").strip().strip('"').strip("'")
    baixo = texto.lower()
    for prefixo in ("bearer ", "bot "):
        if baixo.startswith(prefixo):
            texto = texto[len(prefixo):].strip()
            break
    return texto


def _consultar_conta(token: str) -> tuple[str, str]:
    """(ok | recusado | rede, @usuario).

    A conta entra como o discord.js-selfbot-v13: token cru e os headers do cliente,
    sem o prefixo Bot.
    """
    import urllib.error

    import divulgacao

    token = _normalizar_token_conta(token)
    if not token:
        return "rede", ""
    pedido = urllib.request.Request(
        "https://discord.com/api/v9/users/@me",
        headers=divulgacao.headers_cliente(token, incluir_content_type=False),
    )
    try:
        with urllib.request.urlopen(pedido, timeout=12) as resposta:
            dados = json.loads(resposta.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as exc:
        return ("recusado" if exc.code == 401 else "rede"), ""
    except (OSError, ValueError):
        return "rede", ""
    nome = str(dados.get("username") or dados.get("global_name") or "")
    return ("ok" if nome else "rede"), nome


def _ids_donos(valor: str) -> list[str]:
    """DISCORD_OWNER_ID pode ter vários IDs, separados por vírgula. Só os números, sem repetir."""
    achados: list[str] = []
    for parte in re.split(r"[,;\s]+", valor or ""):
        if parte.isdigit() and parte not in achados:
            achados.append(parte)
    return achados


def _chave_nomes() -> str:
    """Muda quando o dono ou algum token muda, para não mostrar o @ antigo."""
    dono = (os.environ.get("DISCORD_OWNER_ID", "") or "").strip()
    bot_tok = (os.environ.get("DISCORD_TOKEN", "") or "").strip()
    conta_tok = (os.environ.get("DISCORD_CONTA_TOKEN", "") or "").strip()
    return f"{dono}|{bot_tok[-6:]}|{conta_tok[-6:]}"


def _limpar_cache_nomes() -> None:
    _cache_nomes.update(quando=0.0, chave="")


async def config_nomes(request: web.Request) -> web.Response:
    """Nome do bot, @ da conta e @ do dono, para aparecer ao lado de cada campo."""
    import divulgacao

    chave = _chave_nomes()
    fresco = request.query.get("fresco") == "1" or chave != _cache_nomes.get("chave")
    if not fresco and time.monotonic() - _cache_nomes["quando"] < 15:
        return web.json_response(_cache_nomes["dados"])
    bot_tok = os.environ.get("DISCORD_TOKEN", "")
    conta_tok = os.environ.get("DISCORD_CONTA_TOKEN", "")
    dono = (os.environ.get("DISCORD_OWNER_ID", "") or "").strip()
    donos = _ids_donos(dono)

    nome_bot = await asyncio.to_thread(_nome_discord, bot_tok, "/users/@me", bot=True)
    usuario_conta = divulgacao.conta_usuario()
    conta_status = "vazio"
    if conta_tok.strip():
        if usuario_conta:
            conta_status = "ok"
        else:
            conta_status, usuario_conta = await asyncio.to_thread(_consultar_conta, conta_tok)
    nomes_donos = [
        await asyncio.to_thread(_nome_discord, bot_tok, f"/users/{d}", bot=True) for d in donos
    ]
    nome_dono = ", ".join(("@" + n) for n in nomes_donos if n)
    dados = {
        "bot": nome_bot,
        "conta": ("@" + usuario_conta) if usuario_conta else "",
        "conta_status": conta_status,
        "dono": nome_dono,
    }
    # Nome vazio por falha de rede não fica preso: a próxima abertura tenta de novo.
    if dados["dono"] or not donos:
        _cache_nomes.update(quando=time.monotonic(), chave=chave, dados=dados)
    return web.json_response(dados)


async def config(_request: web.Request) -> web.Response:
    import atendimento
    import divulgacao

    ia = atendimento.publico()
    return web.json_response({
            "delivery_chave": _mascara(entrega_api.chave()),
            "delivery_definido": entrega_api.configurado(),
            "delivery_prioridade": entrega_api.prioritaria(),
            "minimo": ENVIO_MINIMO,
            "owner_id": os.environ.get("DISCORD_OWNER_ID", "").strip(),
            "primeiro_acesso": bool(getattr(sys.modules.get("bot"), "AGUARDANDO_CONFIG", False)),
            "discord_token": _mascara(os.environ.get("DISCORD_TOKEN", "")),
            "discord_token_definido": bool(os.environ.get("DISCORD_TOKEN", "").strip()),
            "discord_conta_token": _mascara(os.environ.get("DISCORD_CONTA_TOKEN", "")),
            "discord_conta_definido": bool(os.environ.get("DISCORD_CONTA_TOKEN", "").strip()),
            "discord_conta_recusada": divulgacao.conta_recusada(),
            "navegador_conta": (os.environ.get("NAVEGADOR_CONTA") or "chrome").strip().lower() or "chrome",
            "conta_logada": __import__("navegador_bot").sessao_pronta(),
            "conta_usuario": __import__("navegador_bot").usuario(),
            "gemini_token": _mascara(os.environ.get("GEMINI_API_KEY", "")),
            "gemini_definido": ia["gemini_definido"],
            "gemini_modelo": ia["modelo"],
            "prompt_ia": ia["prompt"],
            "cor": os.environ.get("PAINEL_COR", "").strip() or "#a855f7",
            "fonte": os.environ.get("PAINEL_FONTE", "").strip() if os.environ.get("PAINEL_FONTE", "").strip() in _FONTES_PAINEL else "inter",
        }
    )


async def salvar_config(request: web.Request) -> web.Response:
    corpo = await request.json()
    reiniciar = False
    if "owner_id" in corpo:
        ids = _ids_donos(str(corpo.get("owner_id") or ""))
        bruto = [p for p in re.split(r"[,;\s]+", str(corpo.get("owner_id") or "")) if p]
        if not ids or len(ids) != len({p for p in bruto}) or any(not p.isdigit() for p in bruto):
            return _erro("Os IDs dos donos são os números das contas do Discord, separados por vírgula.")
        _gravar_env("DISCORD_OWNER_ID", ",".join(ids))
        _limpar_cache_nomes()
    token = _segredo_novo(corpo.get("discord_token"))
    if token:
        if len(token) < 20:
            return _erro("Esse token não parece o token do bot.")
        _gravar_env("DISCORD_TOKEN", token)
        _limpar_cache_nomes()
        reiniciar = True
    conta = _normalizar_token_conta(_segredo_novo(corpo.get("discord_conta_token")) or "")
    conta_aceita = ""
    if conta:
        if len(conta) < 20:
            return _erro("Esse token não parece o token da conta.")
        situacao, conta_aceita = await asyncio.to_thread(_consultar_conta, conta)
        if situacao == "recusado":
            return _erro(
                "O Discord não aceitou esse token da conta no cliente selfbot. "
                "A resposta foi não autorizado. Cole outro token de usuário, sem o prefixo Bot."
            )
        _gravar_env("DISCORD_CONTA_TOKEN", conta)
        _limpar_cache_nomes()
    gemini = _segredo_novo(corpo.get("gemini_token"))
    if gemini:
        if len(gemini) < 20:
            return _erro("Esse token não parece a chave do Gemini.")
        _gravar_env("GEMINI_API_KEY", gemini)
    if "gemini_modelo" in corpo and str(corpo.get("gemini_modelo") or "").strip():
        modelo = str(corpo["gemini_modelo"]).strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,80}", modelo):
            return _erro("Nome de modelo do Gemini inválido.")
        _gravar_env("GEMINI_MODEL", modelo)
    if "prompt_ia" in corpo:
        import atendimento

        await asyncio.to_thread(atendimento.salvar, {"prompt_ia": corpo.get("prompt_ia")})
    if "delivery_prioridade" in corpo:
        _gravar_env("DELIVERY_PRIORIDADE", "1" if corpo.get("delivery_prioridade") else "0")
    delivery = _segredo_novo(corpo.get("delivery_chave"))
    if delivery:
        if not re.fullmatch(r"rk_live_[\w.\-]{10,200}", delivery):
            return _erro("Essa não parece a chave da API do Smoking Delivery (ela começa com rk_live_).")
        await asyncio.to_thread(entrega_api.conferir_chave, delivery)  # recusa antes de trocar a que funciona
        _gravar_env("DELIVERY_API_KEY", delivery)
        entrega_api.esquecer()
    if "cor" in corpo:
        cor = str(corpo.get("cor") or "").strip()
        if cor and not re.fullmatch(r"#[0-9a-fA-F]{6}", cor):
            return _erro("Cor inválida (use um hex como #a855f7).")
        _gravar_env("PAINEL_COR", cor)
    if "fonte" in corpo:
        fonte = str(corpo.get("fonte") or "").strip()
        if fonte not in _FONTES_PAINEL:
            return _erro("Fonte inválida.")
        _gravar_env("PAINEL_FONTE", fonte)
    modulo_bot = sys.modules.get("bot")
    iniciando = bool(getattr(modulo_bot, "AGUARDANDO_CONFIG", False)) and all(
        os.environ.get(k, "").strip() for k in ("DISCORD_TOKEN", "DISCORD_OWNER_ID")
    )
    return web.json_response(
        {
            "ok": True,
            "reiniciar": reiniciar and not iniciando,
            "iniciando": iniciando,
            "conta": ("@" + conta_aceita) if conta_aceita else "",
        }
    )


async def testar_gemini(_request: web.Request) -> web.Response:
    import atendimento

    texto = await asyncio.to_thread(atendimento.testar)
    return web.json_response({"ok": True, "mensagem": texto})


async def divulgacao_get(_request: web.Request) -> web.Response:
    import divulgacao

    return web.json_response(await asyncio.to_thread(divulgacao.estado))


async def divulgacao_post(request: web.Request) -> web.Response:
    import divulgacao

    corpo = await request.json()
    dados = await asyncio.to_thread(divulgacao.aplicar, corpo)
    if "ligado" in corpo:
        import conta_ponte

        conta_ponte.preparar_interruptor(bool(corpo.get("ligado")))
        await conta_ponte.sincronizar()
    if corpo.get("canal"):
        try:
            if await divulgacao.atualizar_anuncio(str(corpo["canal"].get("id") or "")):
                dados["aviso"] = "Mensagem atualizada no Discord."
        except EnvioErro as exc:
            dados["aviso"] = f"Texto salvo. {exc}"
    return web.json_response(dados)


async def divulgacao_enviar(request: web.Request) -> web.Response:
    import divulgacao

    corpo = await request.json()
    texto = await divulgacao.enviar_agora(str(corpo.get("id") or ""))
    return web.json_response({"ok": True, "mensagem": texto})


async def backup_get(_request: web.Request) -> web.Response:
    import backup

    return web.json_response({"pasta_padrao": backup.pasta_padrao()})


async def backup_post(request: web.Request) -> web.Response:
    import backup

    corpo = await request.json()
    acao = str(corpo.get("acao") or "")
    pasta = str(corpo.get("pasta") or "")
    if acao == "gerar":
        return web.json_response(await asyncio.to_thread(backup.gerar, pasta))
    if acao == "inspecionar":
        return web.json_response(await asyncio.to_thread(backup.inspecionar, pasta))
    if acao == "restaurar":
        return web.json_response(await asyncio.to_thread(backup.restaurar, pasta))
    return _erro("Ação de backup desconhecida.")


async def acesso_get(_request: web.Request) -> web.Response:
    import acesso_remoto

    return web.json_response(await asyncio.to_thread(acesso_remoto.estado))


async def acesso_post(request: web.Request) -> web.Response:
    import acesso_remoto

    acao = str((await request.json()).get("acao") or "")
    funcoes = {"instalar": acesso_remoto.instalar, "entrar": acesso_remoto.entrar,
               "ligar": acesso_remoto.ligar, "desligar": acesso_remoto.desligar}
    if acao not in funcoes:
        return _erro("Ação desconhecida.")
    return web.json_response(await asyncio.to_thread(funcoes[acao]))


async def atendimento_get(_request: web.Request) -> web.Response:
    import atendimento

    return web.json_response(atendimento.publico())


async def atendimento_post(request: web.Request) -> web.Response:
    import atendimento

    antes = atendimento.carregar()["ler_servidores"]
    corpo = await request.json()
    dados = await asyncio.to_thread(atendimento.salvar, corpo)
    dados["reiniciar"] = dados["ler_servidores"] != antes
    if "ligado" in corpo:
        import conta_ponte

        conta_ponte.preparar_interruptor(bool(corpo.get("ligado")))
        await conta_ponte.sincronizar()
    return web.json_response(dados)


async def envios(_request: web.Request) -> web.Response:
    return web.json_response({"envios": _envios_recentes(100), "fila": _fila()})


async def usuario(request: web.Request) -> web.Response:
    nick = request.query.get("nick", "")
    from bot import _perfil

    exibicao, nome, foto = await asyncio.to_thread(_perfil, nick)
    return web.json_response({"exibicao": exibicao, "nome": nome, "foto": foto})


async def enviar(request: web.Request) -> web.Response:
    import bot

    corpo = await request.json()
    if not await bot._pin_confere(str(corpo.get("pin") or "")):
        await asyncio.sleep(1.5)  # freia tentativas seguidas
        return _erro("PIN incorreto.", 403)
    if "lista" in corpo:
        envios = ler_lista_envios(corpo["lista"], limite=50)
        destinos = []
        for linha, nick, quantidade in envios:
            try:
                exibicao, nome, _foto = await asyncio.to_thread(bot._perfil, nick)
            except EnvioErro as exc:
                return _erro(f"Linha {linha} (@{nick}): {exc}")
            destinos.append((nome, exibicao, quantidade))
        pedidos = [await bot.enfileirar_painel(*destino) for destino in destinos]
        return web.json_response({"ok": True, "pedidos": [pedido.resumo() for pedido in pedidos]})
    try:
        quantidade = int(str(corpo.get("quantidade") or "0").replace(".", ""))
    except ValueError:
        return _erro("A quantidade precisa ser um número.")
    nick, quantidade = validar(str(corpo.get("nick") or ""), quantidade)
    exibicao, nome, _foto = await asyncio.to_thread(bot._perfil, nick)
    pedido = await bot.enfileirar_painel(nome, exibicao, quantidade)
    return web.json_response({"ok": True, "pedido": pedido.resumo()})


async def comprovante(request: web.Request) -> web.Response:
    nome = Path(request.match_info["nome"]).name
    arquivo = LOGS / nome
    if not (nome.startswith("transacoes-") and nome.endswith(".png") and arquivo.exists()):
        return _erro("Comprovante não encontrado.", 404)
    return web.FileResponse(arquivo)


# ---------------------------------------------------------------- loja


# ---------------------------------------------------------------- carteiras dos clientes

_perfis_discord: dict[str, tuple[float, dict]] = {}


def _perfil_discord_bloqueante(cliente_id: str) -> dict:
    """Nome e foto do cliente no Discord (pelo token do bot). Guarda 1 h; falha guarda 10 min."""
    agora = time.time()
    guardado = _perfis_discord.get(cliente_id)
    if guardado and agora < guardado[0]:
        return guardado[1]
    token = (os.environ.get("DISCORD_TOKEN", "") or "").strip()
    perfil: dict = {}
    if token:
        pedido = urllib.request.Request(
            f"https://discord.com/api/v9/users/{cliente_id}",
            headers={"Authorization": "Bot " + token, "User-Agent": "SmokingSender"},
        )
        try:
            with urllib.request.urlopen(pedido, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8", "replace"))
            foto = ""
            if d.get("avatar"):
                foto = f"https://cdn.discordapp.com/avatars/{cliente_id}/{d['avatar']}.png?size=128"
            else:
                foto = f"https://cdn.discordapp.com/embed/avatars/{(int(cliente_id) >> 22) % 6}.png"
            perfil = {"nome": str(d.get("global_name") or d.get("username") or ""), "foto": foto,
                      "usuario": str(d.get("username") or "")}
        except Exception:  # noqa: BLE001 (sem rede, usuário apagado…): fica sem foto
            perfil = {}
    _perfis_discord[cliente_id] = (agora + (3600 if perfil else 600), perfil)
    return perfil


def _clientes_da_carteira() -> dict[str, dict]:
    """Todo cliente que tem carteira, extrato ou pedido, com o que o bot já sabe dele."""
    import loja
    import saldo

    with saldo._trava:
        dados = saldo._ler()
        ids = set(dados["contas"]) | set(dados["robux"]) | {i["cliente"] for i in dados["extrato"] if i.get("cliente")}
    clientes: dict[str, dict] = {}
    for pedido in sorted(loja.recentes(100000), key=lambda p: p.criado):
        item = clientes.setdefault(str(pedido.cliente_id), {})
        item["nome"] = pedido.cliente_nome or item.get("nome", "")
        if pedido.cliente_foto:
            item["foto"] = pedido.cliente_foto
        ids.add(str(pedido.cliente_id))
    for cid in ids:
        clientes.setdefault(cid, {})
    return clientes


def _ficha_cliente(cid: str, base: dict, perfil: dict | None = None) -> dict:
    import loja
    import saldo

    perfil = perfil or {}
    gasto, compras = loja.gasto_do_cliente(int(cid))
    movimentos = saldo.extrato(int(cid), 1)
    return {
        "id": cid,
        "nome": perfil.get("nome") or base.get("nome") or "",
        "usuario": perfil.get("usuario", ""),
        "foto": perfil.get("foto") or base.get("foto") or "",
        "saldo_centavos": saldo.ver(int(cid)),
        "robux": saldo.ver_robux(int(cid)),
        "gasto_centavos": gasto,
        "compras": compras,
        "ultimo_movimento": movimentos[0]["quando"] if movimentos else 0,
    }


async def carteiras_lista(_request: web.Request) -> web.Response:
    import precos
    import saldo

    clientes = await asyncio.to_thread(_clientes_da_carteira)
    faltam = [cid for cid, base in clientes.items() if not base.get("foto")][:30]
    if faltam:
        perfis = await asyncio.gather(*(asyncio.to_thread(_perfil_discord_bloqueante, cid) for cid in faltam))
        achados = dict(zip(faltam, perfis))
    else:
        achados = {}
    fichas = [
        _ficha_cliente(cid, base, achados.get(cid) or (_perfis_discord.get(cid) or (0, {}))[1])
        for cid, base in clientes.items()
    ]
    fichas.sort(key=lambda f: (-(f["saldo_centavos"] > 0 or f["robux"] > 0), -f["ultimo_movimento"], f["nome"].casefold()))
    reais, com_reais = saldo.total_em_saldo()
    robux, com_robux = saldo.total_robux()
    return web.json_response({
        "clientes": fichas,
        "total_reais": precos.reais(reais / 100), "com_reais": com_reais,
        "total_robux": robux, "com_robux": com_robux,
    })


async def carteira_detalhe(request: web.Request) -> web.Response:
    import loja
    import saldo

    cid = request.match_info["id"]
    if not cid.isdigit():
        return _erro("ID de cliente inválido.")
    base = (await asyncio.to_thread(_clientes_da_carteira)).get(cid)
    if base is None:
        return _erro("Esse cliente não tem carteira nem pedidos.", 404)
    perfil = await asyncio.to_thread(_perfil_discord_bloqueante, cid)
    ficha = _ficha_cliente(cid, base, perfil)
    ficha["extrato"] = await asyncio.to_thread(saldo.extrato, int(cid), 60)
    ficha["pedidos"] = [
        {"id": p.id, "estado": p.estado, "robux": p.robux_total, "valor_centavos": p.valor_centavos,
         "criado": p.criado, "contas": [i.usuario for i in p.itens], "observacao": p.observacao}
        for p in await asyncio.to_thread(loja.do_cliente, int(cid), 15)
    ]
    return web.json_response(ficha)


async def carteira_ajuste(request: web.Request) -> web.Response:
    """Mexe na carteira do cliente: somar, tirar ou definir o valor, em reais ou em Robux."""
    import precos
    import saldo

    cid = request.match_info["id"]
    if not cid.isdigit():
        return _erro("ID de cliente inválido.")
    corpo = await request.json()
    moeda = "robux" if corpo.get("moeda") == "robux" else "reais"
    acao = str(corpo.get("acao") or "")
    motivo = str(corpo.get("motivo") or "").strip()[:150]
    if acao not in ("somar", "tirar", "definir"):
        return _erro("Escolha somar, tirar ou definir.")
    try:
        texto = str(corpo.get("valor") or "").strip().replace("R$", "").replace(" ", "")
        if moeda == "robux":
            valor = int(float(texto.replace(".", "").replace(",", ".")))
        else:
            valor = round(float(texto.replace(".", "").replace(",", ".") if "," in texto else texto) * 100)
    except ValueError:
        return _erro("Digite só números, ex.: 12,50 ou 300.")
    if valor < 0 or (valor == 0 and acao != "definir"):
        return _erro("O valor precisa ser maior que zero.")
    atual = saldo.ver_robux(int(cid)) if moeda == "robux" else saldo.ver(int(cid))
    delta = valor if acao == "somar" else -valor if acao == "tirar" else valor - atual
    if delta == 0:
        return _erro("A carteira já está com esse valor.")
    rotulo = {"somar": "soma", "tirar": "retirada", "definir": "ajuste para o valor"}[acao]
    texto_motivo = f"Painel: {rotulo}" + (f" · {motivo}" if motivo else "")
    try:
        if moeda == "robux":
            novo = await asyncio.to_thread(saldo.ajustar_robux, int(cid), delta, texto_motivo)
        else:
            novo = await asyncio.to_thread(saldo.ajustar, int(cid), delta, texto_motivo)
    except EnvioErro as exc:
        return _erro(str(exc))
    return web.json_response({
        "ok": True, "moeda": moeda, "novo": novo,
        "texto": saldo.texto_valor(novo, moeda), "delta": delta,
    })


async def loja_resumo(_request: web.Request) -> web.Response:
    import dataclasses

    import gateways
    import loja
    import precos

    tabela = precos.carregar()
    pedidos = loja.recentes(100)
    hoje_fat = loja.faturamento(1)
    try:
        livre = await asyncio.to_thread(loja.disponivel)
    except Exception:
        livre = 0
    exemplos = [
        {"robux": r, "k": precos.k_texto(precos.k_para(r, tabela)),
         "valor": precos.reais(precos.com_taxa(r, tabela))}
        for r in precos.exemplos_quantidades(tabela)
    ]
    return web.json_response(
        {
            "precos": dataclasses.asdict(tabela),
            "taxa_texto": precos.texto_taxa(tabela),
            "exemplos": exemplos,
            "estoque": livre,
            "ilimitado": loja.ilimitado(),
            "reservado": loja.reservado(),
            "pagamento_ok": gateways.configurado(),
            "gateways": gateways.lista(),
            "gateway_ativo": gateways.nome_ativo(),
            "creds": {
                "pushin_token": _mascara(os.environ.get("PUSHINPAY_TOKEN", "")),
                "mp_token": _mascara(os.environ.get("MERCADOPAGO_TOKEN", "")),
                "mp_email": os.environ.get("MERCADOPAGO_EMAIL", ""),
                "eclipse_url": os.environ.get("ECLIPSEPAY_URL", ""),
                "eclipse_token": _mascara(os.environ.get("ECLIPSEPAY_TOKEN", "")),
                "sharpify_id": _mascara(os.environ.get("SHARPIFY_CLIENT_ID", "")),
                "sharpify_secret": _mascara(os.environ.get("SHARPIFY_CLIENT_SECRET", "")),
                "inter_id": _mascara(os.environ.get("INTER_CLIENT_ID", "")),
                "inter_secret": _mascara(os.environ.get("INTER_CLIENT_SECRET", "")),
                "inter_chave": os.environ.get("INTER_CHAVE", ""),
                "inter_cert": os.environ.get("INTER_CERT", ""),
                "inter_key": os.environ.get("INTER_KEY", ""),
                "inter_senha": _mascara(os.environ.get("INTER_KEY_SENHA", "")),
                "inter_sandbox": os.environ.get("INTER_SANDBOX", "").strip() == "1",
            },
            "pedidos": [p.resumo() for p in pedidos],
            "pagos_hoje": hoje_fat["pedidos"],
            "faturado_hoje": precos.reais(hoje_fat["centavos"] / 100),
            "faturamento": {
                "semana": loja.faturamento(7),
                "mes": loja.faturamento(30),
                "dias90": loja.faturamento(90),
            },
        }
    )


async def salvar_ilimitado(request: web.Request) -> web.Response:
    """Liga ou desliga o estoque ilimitado da loja. Vale na hora, sem reiniciar."""
    import loja

    corpo = await request.json()
    _gravar_env("ESTOQUE_ILIMITADO", "1" if corpo.get("ligado") else "0")
    return web.json_response({"ok": True, "ilimitado": loja.ilimitado()})


async def salvar_gateway(request: web.Request) -> web.Response:
    """Escolhe o gateway ativo e guarda os tokens/URL de cada um."""
    import gateways

    corpo = await request.json()
    ativo = str(corpo.get("ativo") or "").strip().lower()
    if ativo in {g["id"] for g in gateways.lista()}:
        _gravar_env("GATEWAY", ativo)
    for campo, chave in (("pushin_token", "PUSHINPAY_TOKEN"), ("mp_token", "MERCADOPAGO_TOKEN"),
                         ("mp_email", "MERCADOPAGO_EMAIL"), ("eclipse_url", "ECLIPSEPAY_URL"),
                         ("eclipse_token", "ECLIPSEPAY_TOKEN"), ("sharpify_id", "SHARPIFY_CLIENT_ID"),
                         ("sharpify_secret", "SHARPIFY_CLIENT_SECRET"),
                         ("inter_id", "INTER_CLIENT_ID"), ("inter_secret", "INTER_CLIENT_SECRET"),
                         ("inter_chave", "INTER_CHAVE"), ("inter_cert", "INTER_CERT"),
                         ("inter_key", "INTER_KEY"), ("inter_senha", "INTER_KEY_SENHA")):
        valor = _segredo_novo(corpo.get(campo))
        if valor is not None:
            _gravar_env(chave, valor)
    if "inter_sandbox" in corpo:
        _gravar_env("INTER_SANDBOX", "1" if corpo.get("inter_sandbox") else "0")
    return web.json_response({"ok": True, "gateways": gateways.lista(), "ativo": gateways.nome_ativo()})


async def salvar_precos(request: web.Request) -> web.Response:
    import precos

    corpo = await request.json()
    campos = {k: corpo[k] for k in ("modo", "k_fixo", "k100", "k500", "k1000", "faixa1", "faixa2", "faixa3",
                                    "minimo_robux", "minimo_reais", "taxa_pix_modo", "taxa_pix", "taxa_pix_pct",
                                    "k_anuncio") if k in corpo}
    try:
        tabela = precos.carregar()
        for k, v in campos.items():
            setattr(tabela, k, type(getattr(tabela, k))(v))
        precos.salvar(tabela)
    except (ValueError, TypeError) as exc:
        return _erro(str(exc))
    return web.json_response({"ok": True})


async def reentregar_pedido(request: web.Request) -> web.Response:
    import loja_discord

    pedido = await loja_discord.reentregar(request.match_info["id"])
    return web.json_response({"ok": True, "id": pedido.id})


async def trocar_nick_envio(request: web.Request) -> web.Response:
    """Envio da fila que ficou esperando outro nick (painel ou Discord)."""
    import bot

    corpo = await request.json()
    try:
        pedido_id = int(request.match_info["id"])
    except (TypeError, ValueError):
        return _erro("Pedido inválido.")
    try:
        pedido = await bot.trocar_nick(pedido_id, str(corpo.get("nick") or ""))
    except EnvioErro as exc:
        return _erro(str(exc))
    return web.json_response({"ok": True, "pedido": pedido.resumo()})


async def carteira_pedido(request: web.Request) -> web.Response:
    """Itens que falharam (conferidos na Roblox): o que falta vira Robux na carteira do cliente."""
    import loja_discord

    corpo = await request.json() if request.can_read_body else {}
    indice = corpo.get("indice")
    try:
        indice = None if indice is None or indice == "" else int(indice)
    except (TypeError, ValueError):
        return _erro("Item inválido.")
    try:
        pedido, total = await loja_discord.mandar_para_carteira(request.match_info["id"], indice)
    except EnvioErro as exc:
        return _erro(str(exc))
    return web.json_response({"ok": True, "id": pedido.id, "robux": total})


# ---------------------------------------------------------------- PIN e autenticador


def _emitir_sessao() -> str:
    token = secrets.token_urlsafe(24)
    _sessoes.add(token)
    return token


async def painel_cadeado(_request: web.Request) -> web.Response:
    import seguranca

    st = await asyncio.to_thread(seguranca.estado)
    return web.json_response({"tem_pin": st["tem_pin"], "bloqueado": st["bloqueado"]})


async def painel_desbloquear(request: web.Request) -> web.Response:
    import seguranca

    corpo = await request.json()
    try:
        ok = await asyncio.to_thread(seguranca.verificar_pin, str(corpo.get("pin") or ""))
    except EnvioErro as exc:
        return _erro(str(exc))
    if not ok:
        return _erro("PIN incorreto.", 403)
    return web.json_response({"ok": True, "sessao": _emitir_sessao()})


async def seguranca_estado(_request: web.Request) -> web.Response:
    import seguranca

    return web.json_response(await asyncio.to_thread(seguranca.estado))


async def seguranca_acao(request: web.Request) -> web.Response:
    import seguranca

    corpo = await request.json()
    acao = request.match_info["acao"]
    texto = lambda k: str(corpo.get(k) or "").strip()  # noqa: E731
    if acao == "pin":
        feito = await asyncio.to_thread(
            lambda: seguranca.definir_pin(
                texto("novo"), texto("confirmacao"), pin_atual=texto("pin_atual"), codigo_2fa=texto("codigo")
            )
        )
        return web.json_response({"ok": True, "mensagem": f"PIN {feito}.", "sessao": _emitir_sessao()})
    if acao == "pin-remover":
        await asyncio.to_thread(
            lambda: seguranca.remover_pin(pin_atual=texto("pin_atual"), codigo_2fa=texto("codigo"))
        )
        return web.json_response({"ok": True, "mensagem": "PIN removido. O painel e os envios não pedem mais PIN."})
    if acao == "2fa-preparar":
        return web.json_response(await asyncio.to_thread(seguranca.preparar_2fa, texto("pin_atual")))
    if acao == "2fa-ativar":
        await asyncio.to_thread(seguranca.ativar_2fa, texto("codigo"))
        return web.json_response({"ok": True, "mensagem": "Autenticador ativado."})
    if acao == "2fa-desativar":
        await asyncio.to_thread(
            lambda: seguranca.desativar_2fa(pin_atual=texto("pin_atual"), codigo_2fa=texto("codigo"))
        )
        return web.json_response({"ok": True, "mensagem": "Autenticador desativado."})
    if acao == "chave-grupo":
        conta = texto("conta")
        if texto("chave"):
            await asyncio.to_thread(seguranca.salvar_chave_grupo, texto("pin_atual"), conta, texto("chave"))
            return web.json_response({"ok": True, "mensagem": f"Chave de {conta} salva. O pagamento dos grupos dela digita o código sozinho."})
        await asyncio.to_thread(seguranca.apagar_chave_grupo, texto("pin_atual"), conta)
        return web.json_response({"ok": True, "mensagem": f"Chave de {conta} removida."})
    return _erro("Ação desconhecida.", 404)


# ---------------------------------------------------------------- grupos

# ---------------------------------------------------------------- servidor


async def contas_cookies(request: web.Request) -> web.Response:
    """Cookies de todas as contas, para copiar. Pede o PIN sempre: quem tem o cookie entra na conta."""
    import bot

    corpo = await request.json()
    if not await bot._pin_confere(str(corpo.get("pin") or "")):
        await asyncio.sleep(1.5)
        return _erro("PIN incorreto.", 403)
    lista = await asyncio.to_thread(entrega_api.cookies)
    return web.json_response({"cookies": lista}, headers={"Cache-Control": "no-store"})


async def grupos_estado(request: web.Request) -> web.Response:
    """Grupos salvos e os pagamentos dos fundos. `dona` traz os grupos daquela conta."""
    dona = str(request.query.get("dona") or "").strip()
    if dona:
        return web.json_response(await asyncio.to_thread(
            entrega_api.chamar, "GET", f"/tasks/owned-groups?account={quote(dona)}"))
    if not entrega_api.configurado():
        return web.json_response({"configurado": False, "groups": [], "pagamentos": [], "contas": []})
    salvos, pagamentos, contas_site, saldo = await asyncio.gather(
        asyncio.to_thread(entrega_api.chamar, "GET", "/tasks/saved-groups"),
        asyncio.to_thread(entrega_api.chamar, "GET", "/tasks?type=group_pay&take=15"),
        asyncio.to_thread(entrega_api.contas),
        asyncio.to_thread(entrega_api.saldo_guardado),
    )
    return web.json_response({
        "configurado": True, **(salvos or {}), "taxa": saldo.get("feeCents"),
        "prioridade": entrega_api.prioritaria(), "taxa_prioridade": saldo.get("priorityFeeCents"),
        "contas": [c.get("nick") for c in contas_site if not c.get("invalida")],
        "pagamentos": [
            {"id": p["id"], "status": p["status"], "erro": p.get("error") or "",
             **{k: (p.get("payload") or {}).get(k) for k in ("nick", "amount", "groupName")}}
            for p in pagamentos or []
        ],
    })


async def grupos_robux(request: web.Request) -> web.Response:
    """Fundos e pendentes de todos os grupos das contas, já somados pelo site."""
    if not entrega_api.configurado():
        return web.json_response({"groups": [], "fundsTotal": 0, "pendingTotal": 0})
    extra = "?refresh=1" if request.query.get("atualizar") == "1" else ""
    return web.json_response(await asyncio.to_thread(entrega_api.chamar, "GET", f"/tasks/group-funds{extra}", prazo=90))


async def grupos_links(request: web.Request) -> web.Response:
    """Salvar links, ligar/desligar a entrada automática ou tirar da lista."""
    corpo = await request.json()
    if corpo.get("links"):
        links = list(dict.fromkeys(l.strip() for l in str(corpo["links"]).splitlines() if l.strip()))
        if not links:
            return _erro("Cole pelo menos um link de grupo.")
        return web.json_response({"ok": True, "salvos": await asyncio.to_thread(entrega_api.salvar_grupos, links)})
    if corpo.get("remover"):
        rota, dados = f"/tasks/saved-groups/{int(corpo['remover'])}", {"remove": True}
    else:
        rota, dados = f"/tasks/saved-groups/{int(corpo.get('id') or 0)}", {"auto": bool(corpo.get("auto"))}
    r = await asyncio.to_thread(entrega_api.chamar, "POST", rota, dados)
    return web.json_response({"ok": True, **(r if isinstance(r, dict) else {})})


async def grupos_entrar(request: web.Request) -> web.Response:
    """As contas que faltam entram nos grupos salvos. O site cobra por entrada."""
    corpo = await request.json()
    dados = {"groupId": int(corpo["id"])} if corpo.get("id") else {}
    r = await asyncio.to_thread(entrega_api.chamar, "POST", "/tasks/saved-groups/sync", dados)
    return web.json_response({"ok": True, **(r if isinstance(r, dict) else {})})


async def grupos_pagar(request: web.Request) -> web.Response:
    """Paga dos fundos do grupo: qualquer nick com valor, ou completa as contas até o limite do mês."""
    import bot

    corpo = await request.json()
    if not await bot._pin_confere(str(corpo.get("pin") or "")):
        await asyncio.sleep(1.5)
        return _erro("PIN incorreto.", 403)
    completar = bool(corpo.get("completar"))
    if completar:
        pagamentos = [{"nick": str(n)} for n in corpo.get("contas") or []]
    else:
        pagamentos = [{"nick": nick, "amount": q} for _l, nick, q in ler_lista_envios(corpo.get("lista") or "", limite=50, minimo=1, maximo=1_000_000)]
    try:
        r = await asyncio.to_thread(entrega_api.chamar, "POST", "/tasks/group-pays", {
            # Sem grupo, o site escolhe; só com a conta, escolhe entre os grupos dela.
            **({"groupId": int(corpo["grupo"])} if corpo.get("grupo") else {}),
            **({"account": str(corpo["dona"])} if corpo.get("dona") else {}),
            "payments": pagamentos, "completar": completar, "priority": 1 if entrega_api.prioritaria() else 0,
        }, prazo=60)
    except entrega_api.ApiErro as exc:
        if exc.passageiro:
            return _erro("O site não respondeu a tempo e o pagamento PODE ter entrado. Confira a lista de pagamentos antes de repetir.")
        raise
    return web.json_response({"ok": True, **(r if isinstance(r, dict) else {"count": len(pagamentos)})})


_codigos_tentados: set[str] = set()


async def grupos_pendente(_request: web.Request) -> web.Response:
    """Pagamento esperando o código do autenticador. Com a chave da conta salva, responde sozinho."""
    if not entrega_api.configurado():
        return web.json_response({"pendente": None})
    try:
        rodando = await asyncio.to_thread(entrega_api.pagamentos_rodando)
    except EnvioErro:
        return web.json_response({"pendente": None})
    import seguranca

    for tarefa in rodando:
        pedido = tarefa.get("codigo2fa")
        if not pedido or pedido.get("enviado"):
            continue
        dados = tarefa.get("payload") or {}
        dona = str(dados.get("account") or "")
        if pedido.get("tipo") == "autenticador" and not pedido.get("recusado") and tarefa["id"] not in _codigos_tentados:
            codigo = await asyncio.to_thread(seguranca.codigo_grupo, dona)
            if codigo:
                _codigos_tentados.add(tarefa["id"])
                try:
                    await asyncio.to_thread(entrega_api.chamar, "POST", f"/tasks/{tarefa['id']}/codigo", {"codigo": codigo})
                    continue
                except EnvioErro:
                    pass
        return web.json_response({"pendente": {
            "id": tarefa["id"], "tipo": pedido.get("tipo"), "recusado": bool(pedido.get("recusado")), "dona": dona,
            "nick": dados.get("nick"), "robux": dados.get("amount"), "grupo": dados.get("groupName") or "",
        }})
    return web.json_response({"pendente": None})


async def grupos_codigo(request: web.Request) -> web.Response:
    corpo = await request.json()
    codigo = re.sub(r"\D", "", str(corpo.get("codigo") or ""))
    if len(codigo) != 6:
        return _erro("O código do autenticador tem 6 dígitos.")
    tid = str(corpo.get("id") or "")
    if not re.fullmatch(r"[\w-]{1,60}", tid):
        return _erro("Pagamento não encontrado.")
    await asyncio.to_thread(entrega_api.chamar, "POST", f"/tasks/{tid}/codigo", {"codigo": codigo})
    return web.json_response({"ok": True})


def criar_app() -> web.Application:
    app = web.Application(middlewares=[_protecao])
    app.router.add_get("/", pagina)
    app.router.add_static("/static/", PASTA_WEB)
    app.router.add_get("/api/resumo", resumo)
    app.router.add_get("/api/contas", contas)
    app.router.add_post("/api/contas", adicionar_conta)
    app.router.add_post("/api/contas/enviar-para-o-site", enviar_contas_locais)
    app.router.add_post("/api/contas/cookies", contas_cookies)
    app.router.add_delete("/api/contas/{nome}", remover_conta)
    app.router.add_delete("/api/contas/{nome}/responsavel", responsavel_remover)
    app.router.add_post("/api/grupos/pagar", grupos_pagar)
    app.router.add_post("/api/contas/login", entrar_com_senha)
    app.router.add_get("/api/contas/login", entrar_com_senha_estado)
    app.router.add_post("/api/contas/login/cancelar", entrar_com_senha_cancelar)
    app.router.add_post("/api/contas/{nome}/responsavel", responsavel_definir)
    app.router.add_get("/api/config", config)
    app.router.add_get("/api/config/nomes", config_nomes)
    app.router.add_post("/api/config", salvar_config)
    app.router.add_post("/api/vpn/navegador", abrir_navegador_conta)
    app.router.add_post("/api/config/testar-gemini", testar_gemini)
    app.router.add_get("/api/divulgacao", divulgacao_get)
    app.router.add_post("/api/divulgacao", divulgacao_post)
    app.router.add_post("/api/divulgacao/enviar", divulgacao_enviar)
    app.router.add_get("/api/atendimento", atendimento_get)
    app.router.add_get("/api/backup", backup_get)
    app.router.add_post("/api/backup", backup_post)
    app.router.add_get("/api/acesso-remoto", acesso_get)
    app.router.add_post("/api/acesso-remoto", acesso_post)
    app.router.add_post("/api/atendimento", atendimento_post)
    app.router.add_get("/api/envios", envios)
    app.router.add_get("/api/usuario", usuario)
    app.router.add_post("/api/enviar", enviar)
    app.router.add_post("/api/envios/{id}/trocarnick", trocar_nick_envio)
    app.router.add_get("/api/comprovante/{nome}", comprovante)
    app.router.add_get("/api/loja", loja_resumo)
    app.router.add_get("/api/carteiras", carteiras_lista)
    app.router.add_get("/api/carteiras/{id}", carteira_detalhe)
    app.router.add_post("/api/carteiras/{id}/ajuste", carteira_ajuste)
    app.router.add_get("/api/grupos", grupos_estado)
    app.router.add_get("/api/grupos/robux", grupos_robux)
    app.router.add_post("/api/grupos/codigo", grupos_codigo)
    app.router.add_get("/api/grupos/pendente", grupos_pendente)
    app.router.add_post("/api/grupos/entrar", grupos_entrar)
    app.router.add_post("/api/grupos/links", grupos_links)
    app.router.add_post("/api/pedidos/{id}/reentregar", reentregar_pedido)
    app.router.add_post("/api/pedidos/{id}/carteira", carteira_pedido)
    app.router.add_get("/api/painel/cadeado", painel_cadeado)
    app.router.add_post("/api/painel/desbloquear", painel_desbloquear)
    app.router.add_get("/api/seguranca", seguranca_estado)
    app.router.add_post("/api/seguranca/{acao}", seguranca_acao)
    app.router.add_post("/api/precos", salvar_precos)
    app.router.add_post("/api/loja/gateway", salvar_gateway)
    app.router.add_post("/api/loja/ilimitado", salvar_ilimitado)
    return app


async def abrir_navegador_conta(request: web.Request) -> web.Response:
    corpo = await request.json()
    nome = str(corpo.get("navegador") or "").strip().lower()
    import navegador_bot

    if nome not in navegador_bot.NAVEGADORES:
        return _erro("Escolha Chrome, Edge, Brave, Opera ou Opera GX.")
    _gravar_env("NAVEGADOR_CONTA", nome)
    try:
        import conta_ponte

        mensagem = await conta_ponte.abrir_janela(nome)
    except Exception as exc:  # noqa: BLE001
        return _erro(str(exc) or "Não consegui abrir o navegador da conta.")
    return web.json_response({"ok": True, "mensagem": mensagem})


async def iniciar(abrir_navegador: bool = True) -> web.AppRunner:
    """Sobe o painel no loop atual (usado pelo bot e pelo modo sozinho)."""
    import vpn
    from registro import passo

    vpn.bloquear()
    runner = web.AppRunner(criar_app(), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", PORTA).start()
    endereco = f"http://127.0.0.1:{PORTA}"
    passo(f"Painel aberto em {endereco}")
    if abrir_navegador:
        webbrowser.open(endereco)
    return runner


def main() -> None:
    from dotenv import load_dotenv

    from registro import ativar

    load_dotenv(RAIZ / ".env")
    ativar()

    async def _rodar() -> None:
        await iniciar()
        print(f"Painel em http://127.0.0.1:{PORTA} (feche esta janela para parar).")
        await asyncio.Event().wait()

    try:
        asyncio.run(_rodar())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
