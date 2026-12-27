"""Anúncios periódicos em canais do Discord, enviados pela conta.

A mensagem aceita {stock} (e {estoque}), trocado pelo que as contas podem enviar agora.
Se o estoque fica abaixo do mínimo, para de enviar em todos os canais e volta sozinho.

A conta é a que está logada na janela do bot. Este módulo decide o anúncio e o ritmo.
"""

from __future__ import annotations

import asyncio
import base64
import json
import random
import re
import time
import uuid
from pathlib import Path

from fluxo import EnvioErro

ARQUIVO = Path(__file__).resolve().parent / "dados" / "divulgacao.json"
INTERVALO_MINIMO = 30
INTERVALO_MAXIMO = 24 * 60 * 60

_API_VERSAO = 9
_API_BASE = f"https://discord.com/api/v{_API_VERSAO}"
_GATEWAY_PADRAO = f"wss://gateway.discord.gg/?v={_API_VERSAO}&encoding=json"
_DISCORD_EPOCH_MS = 1420070400000
_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) discord/1.0.9210 Chrome/134.0.6998.205 Electron/35.3.0 Safari/537.36"
)

_arquivo_trava = __import__("threading").Lock()
_tarefa: asyncio.Task | None = None
_tarefa_gateway: asyncio.Task | None = None
_proxima: dict[str, float] = {}
_sumiu: dict[str, int] = {}  # 404 seguidos por canal
_SUMIU_LIMITE = 3
_parado = False
_avisou_token = False
_pausa_ate = 0.0
_emojis: dict[str, str] = {}
_emojis_em = 0.0
_EMOJI_CURTO = re.compile(r":([A-Za-z0-9_]{2,32}):")

# Estado da sessão contínua (Gateway + REST persistente)
_sessao = None
_sessao_loop = None
_sessao_token = ""
_ws = None
_gateway_pronto = False
_gateway_evento: asyncio.Event | None = None
_gateway_evento_loop = None
_session_id = ""
_resume_gateway_url = ""
_seq: int | None = None
_token_recusado = ""
_conta_id = ""
_conta_usuario = ""
_props_sessao: dict | None = None
_props_token = ""
_super_props_b64 = ""
_ouvintes_mensagem: list = []

# Controle de rate-limit por rota (espelhando RequestHandler do discord.js)
_buckets: dict[str, str] = {}
_bucket_reset: dict[str, float] = {}
_global_reset = 0.0
_rest_trava: asyncio.Lock | None = None
_rest_trava_loop = None


def token_conta() -> str:
    import navegador_bot

    return "navegador" if navegador_bot.sessao_pronta() else ""


def conta_recusada() -> bool:
    """True quando o Discord já devolveu 4004/401 para o token que está salvo agora."""
    return bool(_token_recusado) and _token_recusado == token_conta()


def gateway_conectado() -> bool:
    import navegador_bot

    return navegador_bot.sessao_pronta()


def marcar_desconectada() -> None:
    global _gateway_pronto
    _gateway_pronto = False
    if _gateway_evento is not None:
        _gateway_evento.clear()


def aplicar_conta_caiu(code: int) -> None:
    global _token_recusado, _gateway_pronto
    _gateway_pronto = False
    if _gateway_evento is not None:
        _gateway_evento.clear()
    if int(code or 0) not in (4004, 401):
        return
    token = token_conta()
    if token in ("", "navegador"):
        if _token_recusado != "janela":
            _token_recusado = "janela"
            _log("Divulgação: a conta saiu do Discord na janela do bot. Entre de novo nessa janela.")
        return
    if _token_recusado == token and token:
        return
    _token_recusado = token
    _log("Divulgação: a conta saiu do Discord na janela do bot. Entre de novo nessa janela.")


def aplicar_conta_pronta(conta_id: str, usuario: str, emojis: dict) -> None:
    global _gateway_pronto, _conta_id, _conta_usuario, _emojis, _emojis_em, _token_recusado
    nova = not _gateway_pronto or _conta_id != str(conta_id or "")
    _conta_id = str(conta_id or "")
    _conta_usuario = str(usuario or "")
    mapa = {str(nome): str(marca) for nome, marca in (emojis or {}).items() if nome and marca}
    if mapa:
        _emojis = mapa
        _emojis_em = time.monotonic()
    _token_recusado = ""
    _gateway_pronto = True
    if _gateway_evento is not None:
        _gateway_evento.set()
    if nova:
        rotulo = f"@{_conta_usuario}" if _conta_usuario else (_conta_id or "conta")
        _log(f"Divulgação: conta logada no navegador como {rotulo}.")


def entregar_mensagem(dados: dict) -> None:
    if not isinstance(dados, dict):
        return
    loop = asyncio.get_running_loop()
    for cb in list(_ouvintes_mensagem):
        try:
            loop.create_task(cb(dados))
        except Exception:
            pass


def conta_id() -> str:
    return _conta_id if gateway_conectado() else ""


def conta_usuario() -> str:
    return _conta_usuario if gateway_conectado() else ""


def registrar_ao_mensagem(callback) -> None:
    """Registra um callback async def cb(mensagem_dict) para eventos MESSAGE_CREATE do Gateway."""
    if callback not in _ouvintes_mensagem:
        _ouvintes_mensagem.append(callback)


def _propriedades_cliente(token: str) -> tuple[dict, str]:
    """Gera propriedades estáveis para a sessão atual (IDENTIFY e X-Super-Properties idênticos)."""
    global _props_sessao, _props_token, _super_props_b64
    if _props_sessao is None or _props_token != token:
        _props_token = token
        _props_sessao = {
            "os": "Windows",
            "browser": "Discord Client",
            "release_channel": "stable",
            "client_version": "1.0.9210",
            "os_version": "10.0.19044",
            "os_arch": "x64",
            "app_arch": "x64",
            "system_locale": "pt-BR",
            "has_client_mods": False,
            "client_launch_id": str(uuid.uuid4()),
            "browser_user_agent": _USER_AGENT,
            "browser_version": "35.3.0",
            "os_sdk_version": "19044",
            "client_build_number": 455964,
            "native_build_number": 69976,
            "client_event_source": None,
            "launch_signature": str(uuid.uuid4()),
            "client_heartbeat_session_id": str(uuid.uuid4()),
            "client_app_state": "focused",
        }
        bruto = json.dumps(_props_sessao, separators=(",", ":"), ensure_ascii=True).encode("ascii")
        _super_props_b64 = base64.b64encode(bruto).decode("ascii")
    return _props_sessao, _super_props_b64


def headers_cliente(token: str, *, incluir_content_type: bool = True) -> dict[str, str]:
    """Headers compatíveis com o cliente desktop oficial do Discord."""
    _, super_b64 = _propriedades_cliente(token)
    headers = {
        "Accept": "*/*",
        "Accept-Language": "pt-BR,pt;q=0.9,en-US;q=0.8,en;q=0.7",
        "Authorization": token,
        "Origin": "https://discord.com",
        "Priority": "u=1, i",
        "Referer": "https://discord.com/channels/@me",
        "Sec-Ch-Ua": '"Not:A-Brand";v="24", "Chromium";v="134"',
        "Sec-Ch-Ua-Mobile": "?0",
        "Sec-Ch-Ua-Platform": '"Windows"',
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
        "User-Agent": _USER_AGENT,
        "X-Debug-Options": "bugReporterEnabled",
        "X-Discord-Locale": "pt-BR",
        "X-Discord-Timezone": "America/Sao_Paulo",
        "X-Super-Properties": super_b64,
    }
    if incluir_content_type:
        headers["Content-Type"] = "application/json"
    return headers


def pode_anunciar(estoque: int, minimo: int) -> bool:
    """True quando o estoque chega no mínimo. 70 com mínimo 100 não anuncia; 100 anuncia."""
    import loja

    return loja.ilimitado() or int(estoque) >= int(minimo)


def texto_estoque(estoque: int) -> str:
    return f"{int(estoque):,}".replace(",", ".")


def normalizar_mensagem(mensagem: str) -> str:
    """O Enter do site fica como quebra de linha, do jeito que o Discord mostra."""
    texto = str(mensagem or "").replace("\r\n", "\n").replace("\r", "\n")
    return texto.strip()


def montar(mensagem: str, estoque: int) -> str:
    import loja

    valor = "Ilimitado" if loja.ilimitado() else texto_estoque(estoque)
    return normalizar_mensagem(mensagem).replace("{stock}", valor).replace("{estoque}", valor)


def _atalho_emoji(texto: str, inicio: int) -> bool:
    """:nome: solto. Não mexe em <:nome:id> nem <a:nome:id>, que já estão prontos."""
    if inicio >= 1 and texto[inicio - 1] == "<":
        return False
    if inicio >= 2 and texto[inicio - 2:inicio] == "<a":
        return False
    return True


def tem_atalho_emoji(texto: str) -> bool:
    return any(_atalho_emoji(texto, m.start()) for m in _EMOJI_CURTO.finditer(texto))


def aplicar_emojis(texto: str, mapa: dict[str, str]) -> str:
    """Troca :nome: pelo emoji da conta, como o cache do discord.js-selfbot-v13."""

    def trocar(achado: re.Match) -> str:
        if not _atalho_emoji(texto, achado.start()):
            return achado.group(0)
        return mapa.get(achado.group(1), achado.group(0))

    return _EMOJI_CURTO.sub(trocar, texto)


def _padrao() -> dict:
    return {"ligado": False, "estoque_minimo": 0, "canais": []}


def carregar() -> dict:
    with _arquivo_trava:
        try:
            dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            dados = _padrao()
    canais = []
    for item in dados.get("canais") or []:
        if isinstance(item, dict) and str(item.get("id") or "").isdigit():
            canais.append(_canal(item, item))
    try:
        minimo = max(0, int(dados.get("estoque_minimo") or 0))
    except (TypeError, ValueError):
        minimo = 0
    return {"ligado": bool(dados.get("ligado", False)), "estoque_minimo": minimo, "canais": canais}


def _gravar(dados: dict) -> None:
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    with _arquivo_trava:
        ARQUIVO.write_text(json.dumps(dados, ensure_ascii=False, indent=2), encoding="utf-8")


def _canal(bruto: dict, anterior: dict | None = None) -> dict:
    canal_id = str(bruto.get("id") or "").strip()
    if not canal_id.isdigit() or not 15 <= len(canal_id) <= 22:
        raise EnvioErro("O ID do canal é o número do canal do Discord (modo desenvolvedor).")
    mensagem = normalizar_mensagem(bruto.get("mensagem") or "")
    if not mensagem:
        raise EnvioErro("Escreva a mensagem do anúncio. Use {stock} onde entra o estoque.")
    if len(mensagem) > 1800:
        raise EnvioErro("A mensagem do anúncio passa de 1800 caracteres.")
    try:
        intervalo = int(bruto.get("intervalo") or 0)
    except (TypeError, ValueError):
        intervalo = 0
    if not INTERVALO_MINIMO <= intervalo <= INTERVALO_MAXIMO:
        raise EnvioErro(f"O intervalo fica entre {INTERVALO_MINIMO} segundos e 24 horas.")
    return {
        "id": canal_id,
        "mensagem": mensagem,
        "intervalo": intervalo,
        "ativo": bool(bruto.get("ativo", True)),
        "ultima_mensagem": str((anterior or {}).get("ultima_mensagem") or bruto.get("ultima_mensagem") or ""),
    }


def _minimo(valor) -> int:
    try:
        minimo = int(valor)
    except (TypeError, ValueError):
        raise EnvioErro("O estoque mínimo é um número.") from None
    if minimo < 0 or minimo > 10_000_000:
        raise EnvioErro("O estoque mínimo não pode ser negativo.")
    return minimo


def aplicar(corpo: dict) -> dict:
    dados = carregar()
    if "ligado" in corpo:
        dados["ligado"] = bool(corpo["ligado"])
        _log("Divulgação: " + ("LIGADA" if dados["ligado"] else "DESLIGADA") + " pelo painel.")
    if "estoque_minimo" in corpo:
        dados["estoque_minimo"] = _minimo(corpo.get("estoque_minimo"))
    if corpo.get("remover"):
        alvo = str(corpo["remover"])
        dados["canais"] = [c for c in dados["canais"] if c["id"] != alvo]
    if corpo.get("canal"):
        bruto = corpo["canal"]
        novo_id = str(bruto.get("id") or "").strip()
        anterior_id = str(corpo.get("id_anterior") or novo_id).strip()
        atual = next((c for c in dados["canais"] if c["id"] == anterior_id), None)
        if atual is None:
            atual = next((c for c in dados["canais"] if c["id"] == novo_id), None)
        base = atual if atual and atual["id"] == novo_id else None
        novo = _canal(bruto, base)
        dados["canais"] = [c for c in dados["canais"] if c["id"] not in {novo["id"], anterior_id}]
        dados["canais"].append(novo)
    _gravar(dados)
    return estado()


def estado() -> dict:
    import loja

    dados = carregar()
    try:
        estoque = loja.nas_contas()
    except Exception:
        estoque = None
    minimo = dados["estoque_minimo"]
    anunciando = (
        dados["ligado"]
        and bool(token_conta())
        and estoque is not None
        and pode_anunciar(estoque, minimo)
        and any(c.get("ativo") for c in dados["canais"])
    )
    return {
        **dados,
        "estoque": estoque,
        "anunciando": anunciando,
        "conta_definido": bool(token_conta()),
        "conta_conectada": gateway_conectado(),
        "conta_usuario": conta_usuario(),
    }


def _log(mensagem: str) -> None:
    from registro import passo

    passo(mensagem)


def desligar_ao_abrir() -> None:
    """O bot abre com a divulgação desligada. O painel é que liga."""
    dados = carregar()
    if not dados["ligado"]:
        return
    dados["ligado"] = False
    _gravar(dados)
    _log("Divulgação: desligada ao abrir o bot. Ligue no painel quando for anunciar.")


async def iniciar(_client=None) -> None:
    global _tarefa
    import conta_ponte

    loop = asyncio.get_running_loop()
    conta_ponte.ligar()
    if _tarefa is None or _tarefa.done():
        _tarefa = loop.create_task(_ciclo())


async def _garantir_gateway(timeout: float = 20.0) -> bool:
    """Espera o processo do discord.js-selfbot-v13 ficar pronto."""
    import conta_ponte

    if not token_conta() or token_conta() == _token_recusado:
        return False
    return await conta_ponte.garantir(timeout)


async def _discord(
    metodo: str,
    caminho: str,
    corpo: dict | None = None,
    tentativa: int = 0,
    *,
    dados_form=None,
) -> dict | list:
    """Fala com o Discord pela conta que está logada na janela do bot."""
    import conta_ponte

    if not token_conta():
        raise EnvioErro("Entre no Discord na janela do bot. A divulgação usa essa conta logada.")
    if token_conta() == _token_recusado:
        raise EnvioErro("A conta saiu do Discord na janela do bot. Entre de novo nessa janela.")
    if dados_form is not None:
        raise EnvioErro("O anexo da conta vai pelo cliente selfbot.")
    if tentativa == 0:
        if not await _garantir_gateway(timeout=20):
            raise EnvioErro("A conta ainda não entrou no Discord na janela do bot.")
    try:
        dados = await conta_ponte.api(metodo, caminho, corpo)
    except conta_ponte.PonteErro as exc:
        if exc.status == 429 and tentativa < 2:
            await asyncio.sleep(min(max(exc.retry_after or 1.5, 0.5), 15.0))
            return await _discord(metodo, caminho, corpo, tentativa + 1)
        if exc.status == 401 or exc.code in (4004, 401):
            aplicar_conta_caiu(4004)
        raise _erro_http(exc.status or 400, json.dumps({"code": exc.code, "message": exc.mensagem})) from None
    if isinstance(dados, (dict, list)):
        return dados
    return {}


def _erro_http(status: int, bruto: str) -> EnvioErro:
    """Traduz o erro do Discord sem incluir o token nem o corpo inteiro."""
    codigo = None
    try:
        dados = json.loads(bruto)
        if isinstance(dados, dict):
            codigo = dados.get("code")
    except ValueError:
        dados = None
    if status == 401:
        return EnvioErro("A conta não está logada na janela do bot. Entre no Discord nessa janela.")
    if codigo == 340002:
        return EnvioErro(
            "O Discord limitou os envios desta conta (código 340002). Abra o Discord na conta, veja se pede "
            "verificação e evite usar um token gerado em VPN/IP diferente da sua rede atual."
        )
    if status == 403:
        return EnvioErro("A conta não tem permissão nesse canal.")
    if status == 404:
        return EnvioErro("Canal ou mensagem não encontrado.")
    return EnvioErro(f"O Discord recusou ({status}).")


def _marcar_emoji(emoji: dict) -> str:
    nome = str(emoji.get("name") or "")
    identificador = str(emoji.get("id") or "")
    if not re.fullmatch(r"[A-Za-z0-9_]{2,32}", nome) or not identificador.isdigit():
        return ""
    prefixo = "a" if emoji.get("animated") else ""
    return f"<{prefixo}:{nome}:{identificador}>"


async def _mapa_emojis() -> dict[str, str]:
    """Emojis dos servidores da conta. Usa o cache do Gateway quando conectado."""
    global _emojis, _emojis_em
    if gateway_conectado() and _emojis:
        return _emojis
    agora = time.monotonic()
    if agora - _emojis_em < 600 and _emojis_em:
        return _emojis
    guilds = await _discord("GET", "/users/@me/guilds")
    mapa: dict[str, str] = {}
    if isinstance(guilds, list):
        ids = [str(g.get("id") or "") for g in guilds if isinstance(g, dict)]
        ids = [gid for gid in ids if gid.isdigit()]

        async def ler(gid: str) -> list:
            try:
                lista = await _discord("GET", f"/guilds/{gid}/emojis")
            except EnvioErro:
                return []
            return lista if isinstance(lista, list) else []

        for lista in await asyncio.gather(*(ler(gid) for gid in ids)):
            for emoji in lista:
                if not isinstance(emoji, dict):
                    continue
                marca = _marcar_emoji(emoji)
                nome = str(emoji.get("name") or "")
                if marca and nome not in mapa:
                    mapa[nome] = marca
    _emojis = mapa
    _emojis_em = time.monotonic()
    return mapa


async def _ciclo() -> None:
    while True:
        try:
            await _rodada()
        except Exception as exc:  # noqa: BLE001
            _log(f"Divulgação: falha no ciclo: {exc}")
        await asyncio.sleep(5)


async def _rodada() -> None:
    global _parado, _avisou_token, _pausa_ate
    dados = carregar()
    if not dados["ligado"]:
        return  # desligado pelo interruptor do painel
    token = token_conta()
    if not token:
        if not _avisou_token:
            _avisou_token = True
            _log("Divulgação: a conta ainda não entrou no Discord na janela do bot. Nada é enviado até esse login.")
        return
    _avisou_token = False
    if token == _token_recusado:
        return
    if time.monotonic() < _pausa_ate:
        return
    ativos = [c for c in dados["canais"] if c.get("ativo")]
    if not ativos:
        return
    import loja

    try:
        estoque = await asyncio.to_thread(loja.nas_contas)
    except Exception as exc:  # noqa: BLE001
        _log(f"Divulgação: não consegui ler o estoque: {exc}")
        return
    minimo = dados["estoque_minimo"]
    if not pode_anunciar(estoque, minimo):
        if not _parado:
            _parado = True
            _log(
                f"Divulgação: estoque {texto_estoque(estoque)} abaixo do mínimo "
                f"{texto_estoque(minimo)}. Parei de enviar nos servidores."
            )
        return
    if _parado:
        _parado = False
        _log(
            f"Divulgação: estoque {texto_estoque(estoque)} atingiu o mínimo "
            f"{texto_estoque(minimo)}. Voltei a anunciar."
        )

    # Aguarda a sessão contínua no Gateway antes de disparar o primeiro anúncio
    if not gateway_conectado():
        ok = await _garantir_gateway(timeout=15.0)
        if not ok:
            return

    agora = time.monotonic()
    enviou_um = False
    for canal in ativos:
        if agora < _proxima.get(canal["id"], 0):
            continue
        if enviou_um:
            await asyncio.sleep(random.uniform(0.8, 2.0))
        try:
            await _enviar(canal, estoque)
            enviou_um = True
            _sumiu.pop(canal["id"], None)
        except EnvioErro as exc:
            _log(f"Divulgação: canal {canal['id']}: {exc}")
            if "não encontrado" in str(exc):
                _sumiu[canal["id"]] = _sumiu.get(canal["id"], 0) + 1
                if _sumiu[canal["id"]] >= _SUMIU_LIMITE:
                    await _desligar_canal_sumido(canal)
                    continue
            if "340002" in str(exc):
                _pausa_ate = time.monotonic() + 30 * 60
                _log("Divulgação: pausando envios automáticos por 30 minutos devido ao limite 340002.")
                return
        # Variação natural no intervalo para não repetir em segundos exatos
        jitter = random.uniform(5.0, min(25.0, max(6.0, canal["intervalo"] * 0.05)))
        _proxima[canal["id"]] = time.monotonic() + _espera_do_canal(canal) + jitter


async def _desligar_canal_sumido(canal: dict) -> None:
    """Canal apagado (ou a conta saiu do servidor): para de tentar e avisa o dono."""
    _sumiu.pop(canal["id"], None)
    dados = carregar()  # carregar e _gravar já usam a trava do arquivo
    for item in dados["canais"]:
        if item["id"] == canal["id"]:
            item["ativo"] = False
    _gravar(dados)
    texto = (
        f"Divulgação: o canal {canal['id']} não existe mais para a conta ({_SUMIU_LIMITE} tentativas). "
        "Desliguei ele. Troque o link em Divulgação."
    )
    _log(texto)
    try:
        import loja_discord

        await loja_discord._avisar_dono(f"⚠️ {texto}")
    except Exception:  # noqa: BLE001
        pass


async def enviar_agora(canal_id: str) -> str:
    _log(f"Divulgação: enviar agora no canal {canal_id}.")
    dados = carregar()
    canal = next((c for c in dados["canais"] if c["id"] == str(canal_id)), None)
    if canal is None:
        raise EnvioErro("Esse canal não está na divulgação.")
    if not token_conta():
        raise EnvioErro("Entre no Discord na janela do bot. A divulgação usa essa conta logada.")
    import loja

    estoque = await asyncio.to_thread(loja.nas_contas)
    if not pode_anunciar(estoque, dados["estoque_minimo"]):
        raise EnvioErro(
            f"Estoque {texto_estoque(estoque)} abaixo do mínimo {texto_estoque(dados['estoque_minimo'])}. "
            "Nada foi enviado."
        )
    await _enviar(canal, estoque)
    jitter = random.uniform(5.0, min(25.0, max(6.0, canal["intervalo"] * 0.05)))
    _proxima[canal["id"]] = time.monotonic() + _espera_do_canal(canal) + jitter
    return f"Anúncio enviado. Estoque {texto_estoque(estoque)}."


async def _texto(canal: dict, estoque: int) -> str:
    texto = montar(canal["mensagem"], estoque)
    if tem_atalho_emoji(texto):
        try:
            texto = aplicar_emojis(texto, await _mapa_emojis())
        except EnvioErro as exc:
            _log(f"Divulgação: não consegui ler os emojis da conta: {exc}")
    return texto[:2000]


async def atualizar_anuncio(canal_id: str) -> bool:
    """Reescreve a mensagem que já está no Discord, sem apagar e enviar outra."""
    dados = carregar()
    canal = next((c for c in dados["canais"] if c["id"] == str(canal_id)), None)
    if canal is None or not str(canal.get("ultima_mensagem") or "").isdigit() or not token_conta():
        return False
    import loja

    estoque = await asyncio.to_thread(loja.nas_contas)
    if not pode_anunciar(estoque, dados["estoque_minimo"]):
        return False
    texto = await _texto(canal, estoque)
    await _discord("PATCH", f"/channels/{canal['id']}/messages/{canal['ultima_mensagem']}", {"content": texto})
    _log(f"Divulgação: mensagem editada no canal {canal['id']}.")
    return True


_modo_lento: dict[str, int] = {}  # segundos de modo lento de cada canal, lidos do Discord


def _espera_do_canal(canal: dict) -> float:
    """O intervalo do canal, ou o modo lento dele (+10 s) se for maior: antes disso o Discord
    segura a mensagem na caixa e o envio só falha."""
    return max(float(canal["intervalo"]), _modo_lento.get(str(canal["id"]), 0) + 10.0)


async def _link_canal(canal_id: str) -> str:
    """O canal abre pela barra de endereço, nunca pelo clique na lista."""
    dados = await _discord("GET", f"/channels/{canal_id}")
    if isinstance(dados, dict):
        lento = int(dados.get("rate_limit_per_user") or 0)
        _modo_lento[str(canal_id)] = lento
        if lento > 0:
            _log(f"Divulgação: o canal {canal_id} tem modo lento de {lento} s.")
    guild = ""
    if isinstance(dados, dict):
        guild = str(dados.get("guild_id") or "")
    if guild.isdigit():
        return f"https://discord.com/channels/{guild}/{canal_id}"
    return f"https://discord.com/channels/@me/{canal_id}"


async def _enviar(canal: dict, estoque: int) -> None:
    texto = await _texto(canal, estoque)
    import conta_ponte

    url = await _link_canal(canal["id"])
    _log(f"Divulgação: abrindo {url} para colar o anúncio.")
    try:
        enviada = await conta_ponte.tela("divulgacao", url, texto, "colar")
    except conta_ponte.PonteErro as exc:
        raise EnvioErro(exc.mensagem or "A janela da conta não enviou o anúncio.") from None
    dados = carregar()
    for item in dados["canais"]:
        if item["id"] == canal["id"]:
            item["ultima_mensagem"] = str(enviada.get("id") or "")
    _gravar(dados)
    canal["ultima_mensagem"] = str(enviada.get("id") or "")
    _log(f"Divulgação: anúncio enviado pela conta no canal {canal['id']} com estoque {texto_estoque(estoque)}.")
