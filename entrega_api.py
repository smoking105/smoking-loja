"""Entregas, contas e grupos pela API do SMK automations.

O bot não envia Robux: cria a entrega no site, acompanha e baixa o comprovante. As contas do
Roblox ficam no site. A chave da API e a entrega prioritária (2x a taxa) são escolhidas no painel.

Cada parte de uma entrega leva um código fixo (externalId), gravado em logs/entregas_api.json
ANTES da chamada. Se a internet cair ou o bot reiniciar, a mesma chamada devolve a mesma
tarefa: nunca nasce um segundo envio.
"""

from __future__ import annotations

import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from fluxo import ENVIO_MINIMO, DestinatarioLimitado, EnvioErro

log = logging.getLogger("entrega_api")

SITE = "https://painel.smokingstore.shop"
PASTA_LOGS = Path(__file__).resolve().parent / "logs"
ARQUIVO = PASTA_LOGS / "entregas_api.json"
MAXIMO_POR_ENVIO = 10_000
PAUSA = 2.0  # entre uma consulta e outra da mesma entrega
ESPERA_RECUPERAVEL = 60 * 60  # sem saldo, sem estoque ou com a chave recusada: segura o pedido pago
ESPERA_COMPROVANTE = 40.0
SEM_CHAVE = "Cole a chave da API do SMK automations em Configurações no painel do bot."

_trava = threading.RLock()  # o registro das entregas
_trava_cache = threading.RLock()  # consultas ao site: separada, para a rede não segurar o registro
_cache: dict[str, tuple[float, object]] = {}


class ApiErro(EnvioErro):
    """`status` 0 = o site não respondeu (não se sabe se a chamada valeu)."""

    def __init__(self, mensagem: str, status: int = 0) -> None:
        super().__init__(mensagem)
        self.status = status

    @property
    def passageiro(self) -> bool:
        return self.status == 0 or self.status == 429 or self.status >= 500

    @property
    def recuperavel(self) -> bool:
        """O dono resolve (saldo, estoque, chave) e a mesma entrega segue."""
        return self.status in (401, 402, 403) or bool(
            re.search(r"saldo insuficiente|estoque insuficiente", str(self), re.I)
        )


# ---------------------------------------------------------------- configuração e chamadas


def chave() -> str:
    return os.environ.get("DELIVERY_API_KEY", "").strip()


def configurado() -> bool:
    return bool(chave())


def prioritaria() -> bool:
    """Entrega prioritária: passa na frente da fila do site e paga 2x a taxa."""
    return os.environ.get("DELIVERY_PRIORIDADE", "").strip() == "1"


def _site() -> str:
    """Só o site oficial. Endereço local serve para testar o site neste PC."""
    url = os.environ.get("DELIVERY_URL", "").strip().rstrip("/")
    return url if re.fullmatch(r"http://(localhost|127\.0\.0\.1)(:\d+)?", url) else SITE


def chamar(metodo: str, rota: str, corpo=None, *, credencial: str | None = None, prazo: float = 30):
    ck = chave() if credencial is None else credencial.strip()
    if not ck:
        raise ApiErro(SEM_CHAVE, 401)
    pedido = urllib.request.Request(
        f"{_site()}/api{rota}",
        data=None if corpo is None else json.dumps(corpo).encode(),
        method=metodo,
        headers={"Authorization": f"Bearer {ck}", "Content-Type": "application/json",
                 "Accept": "application/json", "User-Agent": "SmokingSender"},
    )
    try:
        with urllib.request.urlopen(pedido, timeout=prazo) as resposta:
            return json.loads(resposta.read().decode("utf-8") or "null")
    except urllib.error.HTTPError as exc:
        try:
            dados = json.loads(exc.read().decode("utf-8", errors="replace") or "{}")
        except ValueError:
            dados = {}
        texto = dados.get("message") if isinstance(dados, dict) else ""
        if isinstance(texto, list):
            texto = ", ".join(str(t) for t in texto)
        raise ApiErro(str(texto or f"O SMK automations respondeu {exc.code}."), exc.code) from exc
    except (OSError, ValueError) as exc:
        raise ApiErro("O SMK automations não respondeu agora.") from exc


def _guardado(nome: str, segundos: float, ler):
    """Um pedido por vez de cada consulta; quem chega junto usa a mesma resposta."""
    with _trava_cache:
        salvo = _cache.get(nome)
        if salvo and time.monotonic() - salvo[0] < segundos:
            return salvo[1]
        valor = ler()
        _cache[nome] = (time.monotonic(), valor)
        return valor


def esquecer() -> None:
    _cache.clear()


# ---------------------------------------------------------------- saldo, contas e estoque


def saldo(credencial: str | None = None) -> dict:
    return chamar("GET", "/balance", credencial=credencial)


def contas() -> list[dict]:
    r = _guardado("contas", 10, lambda: chamar("GET", "/tasks/plus-accounts"))
    return list((r or {}).get("accounts") or [])


def situacao_contas() -> dict:
    return dict(_guardado("contas", 10, lambda: chamar("GET", "/tasks/plus-accounts")) or {})


def saldo_guardado() -> dict:
    return dict(_guardado("saldo", 20, saldo) or {})


def adiantar(quantidade: int) -> None:
    """Enquanto o comprador paga: o site deixa aberta a conta que deve enviar. Não pede entrega."""
    if quantidade < 10 or not configurado():
        return
    try:
        chamar("POST", "/tasks/adiantar", {"amount": int(quantidade)}, prazo=10)
    except ApiErro as exc:  # só adianta o serviço: a entrega acontece do mesmo jeito
        log.info("não adiantei a entrega: %s", exc)


def definir_responsavel(nick: str, cookie: str) -> dict:
    """Conta de menor: o site aprova os envios dela com a conta do responsável."""
    if len(cookie.strip()) < 50:
        raise EnvioErro("Cole o cookie .ROBLOSECURITY da conta do responsável.")
    r = chamar("POST", f"/tasks/plus-accounts/{urllib.parse.quote(nick)}/responsavel", {"cookie": cookie.strip()}, prazo=60)
    esquecer()
    return r or {}


def remover_responsavel(nick: str) -> None:
    chamar("POST", f"/tasks/plus-accounts/{urllib.parse.quote(nick)}/responsavel/remover", {})
    esquecer()


def pagamentos_rodando() -> list[dict]:
    return list(_guardado("pagamentos", 4, lambda: chamar("GET", "/tasks?type=group_pay&status=RUNNING&take=5")) or [])


def conferir_chave(credencial: str) -> None:
    """Testa a chave e as permissões que o bot usa, sem mudar nada no site."""
    faltam = []
    for rota, nome in (("/balance", "saldo"), ("/stock", "estoque"), ("/tasks/plus-accounts", "contas"),
                       ("/tasks?take=1", "tarefas"), ("/tasks/saved-groups", "grupos")):
        try:
            chamar("GET", rota, credencial=credencial)
        except ApiErro as exc:
            if exc.status == 403:
                faltam.append(nome)
            elif exc.status == 401:
                raise EnvioErro("O SMK automations não reconheceu essa chave.") from exc
            else:
                raise
    if faltam:
        raise EnvioErro(f"Falta permissão nesta chave: {', '.join(faltam)}. Crie outra com leitura e escrita de contas, "
                        "tarefas e grupos, e leitura de saldo e estoque.")


def cookies() -> list[str]:
    """Os cookies das contas que valem no site. A chave precisa da permissão "Copiar os cookies"."""
    try:
        r = chamar("GET", "/tasks/plus/cookies")
    except ApiErro as exc:
        if exc.status == 403:
            raise EnvioErro("Esta chave não pode copiar cookies. No SMK automations, em API Keys, edite a chave "
                            "e marque \"Copiar os cookies das contas\".") from exc
        if exc.status == 404:
            raise EnvioErro("O SMK automations ainda não tem essa função. Tente depois que ele atualizar.") from exc
        raise
    return [str(c) for c in (r or {}).get("cookies") or []]


GRUPOS_POR_VEZ = 50


def salvar_grupos(links: list[str]) -> int:
    """Salva os links em partes, para o site ter tempo de conferir cada grupo na Roblox."""
    feitos = 0
    for i in range(0, len(links), GRUPOS_POR_VEZ):
        parte = links[i:i + GRUPOS_POR_VEZ]
        try:
            chamar("POST", "/tasks/saved-groups", {"links": parte}, prazo=90)
        except ApiErro as exc:
            if feitos:
                raise ApiErro(f"{feitos} link(s) salvo(s). O resto parou: {exc}", exc.status) from exc
            raise
        feitos += len(parte)
    return feitos


def pode_enviar(conta: dict) -> int:
    if conta.get("plus") is not True or conta.get("invalida"):
        return 0
    pode = min(int(conta.get("robux") or 0), int(conta.get("canSend") or 0))
    return pode if pode >= ENVIO_MINIMO else 0


def market_ativo() -> bool:
    if "DELIVERY_MARKET_ENABLED" in os.environ:
        return os.environ["DELIVERY_MARKET_ENABLED"].strip() == "1"
    # Compatibilidade com instalações que já usavam o Market.
    antigo = os.environ.get("DELIVERY_MARKET_CENTS", "0").strip()
    return antigo.isdigit() and 0 < int(antigo) <= 1000000


def disponibilidade_market(itens=None) -> dict:
    dados = {}
    if itens:
        dados["items"] = [{"nick": i.usuario.strip().lstrip("@"), "amount": int(i.quantidade)} for i in itens]
    return chamar("POST", "/market/availability", dados, prazo=15)


def _consultar(tid: str) -> dict:
    if not tid.startswith("mk-"):
        return chamar("GET", f"/tasks/{tid}")
    r = chamar("GET", "/market/orders/" + tid[3:])
    status = r["status"]
    state = {"DONE": "SUCCESS", "PARTIAL": "FAILED", "REFUNDED": "FAILED"}.get(status, "RUNNING")
    return {"status": state, "sent": r["delivered"], "receipts": r.get("receipts", []),
            "errorCode": "PARCIAL" if r["delivered"] else "DEVOLVIDO",
            "error": "Confira a devolução no Market." if state == "FAILED" else ""}


def estoque(forcar: bool = False, *, loja_market: bool = False) -> int:
    """Robux que as contas podem enviar, SEM descontar as entregas deste bot em andamento.

    O site já desconta a própria fila e a loja desconta os pedidos dela. Devolver aqui o que é
    do bot evita tirar duas vezes a mesma venda do estoque."""
    if not configurado():
        return 0
    if forcar:
        _cache.pop("estoque", None)
    if loja_market and market_ativo():
        nome = "market"
        if forcar:
            _cache.pop(nome, None)
        r = _guardado(nome, 10, disponibilidade_market)
        return int(r["stock"]) + _minhas_na_fila() if r["online"] else 0
    r = _guardado("estoque", 10, lambda: chamar("GET", "/stock")) or {}
    return max(0, int(r.get("stock") or 0)) + _minhas_na_fila()


def _minhas_na_fila() -> int:
    with _trava:
        return sum(
            p["amount"] for r in _ler().values() if not r.get("fim") and not r.get("fechado")
            for p in r["partes"] if p.get("task") and p.get("estado") not in FIM
        )


# ---------------------------------------------------------------- registro das entregas

FIM = ("SUCCESS", "FAILED", "CANCELED")


def _ler() -> dict:
    try:
        dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        # Sem o registro não dá para saber o que já foi pedido: melhor parar do que enviar de novo.
        raise EnvioErro("O registro das entregas (logs/entregas_api.json) está ilegível. Nada foi enviado.") from exc
    return dados if isinstance(dados, dict) else {}


def _gravar(dados: dict) -> None:
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    provisorio = ARQUIVO.with_suffix(".tmp")
    with open(provisorio, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(provisorio, ARQUIVO)


def _salvar(codigo: str, registro: dict) -> None:
    with _trava:
        dados = _ler()
        dados[codigo] = registro
        # As concluídas saem depois de 3 dias, que é quanto o site guarda o comprovante.
        velho = time.time() - 3 * 86400
        _gravar({k: v for k, v in dados.items() if not v.get("fechado") or v.get("quando", 0) > velho})


def _registro(codigo: str, nick: str, quantidade: int) -> dict:
    """O da tentativa em aberto, ou um novo. Tentativa já fechada pela loja começa outra rodada."""
    with _trava:
        atual = _ler().get(codigo)
        if atual and not atual.get("fechado"):
            return atual
        novo = {"nick": nick, "total": int(quantidade), "rodada": secrets.token_hex(4), "partes": [],
                "fim": None, "fechado": False, "quando": time.time()}
        _salvar(codigo, novo)
        return novo


def em_andamento(codigo: str) -> bool:
    """O bot parou no meio desta entrega e ela pode ser retomada sem risco de repetir."""
    with _trava:
        atual = _ler().get(codigo)
    return bool(atual) and not atual.get("fechado")


def fechar(codigo: str) -> None:
    """A loja já gravou o resultado: a próxima tentativa deste item é uma entrega nova.

    Se alguma parte ainda não tem resultado do site, fica aberta: a próxima tentativa continua a mesma."""
    with _trava:
        atual = _ler().get(codigo)
        if atual and not atual.get("fechado") and all(p.get("estado") in FIM for p in atual["partes"]):
            atual["fechado"] = True
            _salvar(codigo, atual)


# ---------------------------------------------------------------- entrega


def _falta_pedir(registro: dict) -> int:
    """O que ainda não tem tarefa valendo: total menos o que saiu, o que está na fila e o incerto."""
    usado = sum(
        p["amount"] if p.get("estado") not in ("FAILED", "CANCELED") or p.get("incerto") else p.get("saiu", 0)
        for p in registro["partes"]
    )
    return registro["total"] - usado


def _tamanho_da_parte(falta: int, maximo: int) -> int:
    """Nunca deixa um resto menor que o envio mínimo da Roblox."""
    parte = min(falta, maximo, MAXIMO_POR_ENVIO)
    resto = falta - parte
    if 0 < resto < ENVIO_MINIMO:
        parte -= ENVIO_MINIMO - resto
    return parte if parte >= ENVIO_MINIMO else 0


def _pedir_parte(codigo: str, registro: dict, parte: dict) -> None:
    corpo = {
        "type": "plus_send",
        "payload": {"nick": registro["nick"], "amount": parte["amount"], "account": ""},
        "priority": 1 if parte["prioridade"] else 0,
        "externalId": parte["ext"],
    }
    if parte.get("market"):
        r = chamar("POST", "/market/supply", {"nick": registro["nick"].strip().lstrip("@"),
            "amount": parte["amount"], "requestId": "bot:" + parte["ext"]})
        tarefa = {"id": "mk-" + r["id"], "status": "QUEUED"}
    else:
        tarefa = chamar("POST", "/tasks", corpo)
    parte["task"], parte["estado"] = str(tarefa["id"]), str(tarefa.get("status") or "QUEUED")
    _salvar(codigo, registro)
    esquecer()


def _criar_partes(codigo: str, registro: dict) -> None:
    """Pede ao site tudo o que falta. Cada envio sai de uma conta só: pedido maior vira partes."""
    for parte in list(registro["partes"]):
        if not parte.get("task") and not parte.get("estado"):
            _tentar_parte(codigo, registro, parte)  # o bot parou antes de saber a resposta
    maximo = MAXIMO_POR_ENVIO
    while (falta := _falta_pedir(registro)) > 0:
        tamanho = _tamanho_da_parte(falta, maximo)
        if not tamanho:
            raise ApiErro(f"Estoque insuficiente: nenhuma conta cobre os {falta} Robux que faltam.", 400)
        parte = {"ext": f"{registro['rodada']}-{len(registro['partes']) + 1}", "amount": tamanho,
                 "prioridade": prioritaria(), "market": registro.get("market", 0), "task": "", "estado": ""}
        registro["partes"].append(parte)
        _salvar(codigo, registro)
        try:
            _tentar_parte(codigo, registro, parte)
        except ApiErro as exc:
            maior = re.search(r"maior pode enviar (\d+)", str(exc))
            novo = _tamanho_da_parte(falta, int(maior.group(1))) if maior else 0
            if not novo or novo >= tamanho:
                raise
            maximo = int(maior.group(1))


def _tentar_parte(codigo: str, registro: dict, parte: dict) -> None:
    """Sem resposta do site, repete a MESMA chamada (o código impede criar duas)."""
    from registro import passo

    avisou = False
    while True:
        try:
            _pedir_parte(codigo, registro, parte)
            return
        except ApiErro as exc:
            if not exc.passageiro:
                # O site recusou: esta parte não existe lá.
                registro["partes"].remove(parte)
                _salvar(codigo, registro)
                raise
            if not avisou:
                avisou = True
                passo(f"Delivery: {exc} Tentando de novo até responder.")
            time.sleep(PAUSA * 2)


def _acompanhar(codigo: str, registro: dict, ao_sair, refazer_ja: bool = False) -> dict | None:
    """Espera as partes abertas. Devolve a primeira que falhou, ou None se todas saíram.

    `refazer_ja`: parte que falhou sem enviar nada volta na hora, com as outras ainda andando."""
    falhou, avisado = None, 0
    while True:
        abertas = [p for p in registro["partes"] if p.get("task") and p.get("estado") not in FIM]
        for parte in abertas:
            try:
                tarefa = _consultar(parte["task"])
            except ApiErro as exc:
                if exc.status == 404:
                    tarefa = {"status": "FAILED", "errorCode": "INCERTO", "error": "A entrega sumiu do site."}
                else:
                    continue  # site fora do ar: a tarefa segue lá, só não dá para ver agora
            estado = str(tarefa.get("status") or "")
            if estado not in FIM:
                continue
            parte["estado"] = estado
            parte["erro"] = str(tarefa.get("error") or "")[:600]
            parte["motivo"] = str(tarefa.get("errorCode") or "FALHA")
            parte["conta"] = str((tarefa.get("result") or {}).get("account") or "")
            if estado == "CANCELED" and not parte.get("cancelei"):
                parte["motivo"], parte["erro"] = "CANCELADA", "A entrega foi cancelada no SMK automations."
                falhou = falhou or parte
            if estado == "FAILED":
                parte["incerto"] = parte["motivo"] == "INCERTO"
                if parte["motivo"] != "INCERTO":  # parou no meio, com o que saiu confirmado
                    parte["saiu"] = min(parte["amount"], int(tarefa.get("sent") or 0))
                falhou = falhou or parte
            _salvar(codigo, registro)
            if falhou and falhou["motivo"] in ("INCERTO", "PARCIAL", "DESTINATARIO"):
                _cancelar_na_fila(registro)  # já, antes que outra parte comece
        if ao_sair and _enviado(registro) != avisado:
            avisado = _enviado(registro)
            ao_sair(avisado)
        if refazer_ja and falhou and falhou["motivo"] == "FALHA" and not falhou.get("incerto") and _sem_volta(registro) is None:
            return falhou
        if not [p for p in registro["partes"] if p.get("task") and p.get("estado") not in FIM]:
            return falhou
        time.sleep(PAUSA)


def _cancelar_na_fila(registro: dict) -> None:
    """O destinatário não pode receber (ou há dúvida): as partes que nem começaram não saem."""
    for parte in registro["partes"]:
        if not parte.get("market") and parte.get("task") and parte.get("estado") not in FIM and not parte.get("cancelei"):
            parte["cancelei"] = True
            try:
                chamar("POST", f"/tasks/{parte['task']}/cancel", {})
            except ApiErro:
                pass  # já começou: o resultado dela vem pela consulta


def _sem_volta(registro: dict) -> dict | None:
    """Parte que já decidiu a entrega (dúvida ou nick recusado), inclusive de antes de reiniciar."""
    return next(
        (p for p in registro["partes"] if p.get("incerto") or p.get("motivo") in ("DESTINATARIO", "PARCIAL")), None)


def soltar_avulsas() -> None:
    """Ao abrir: envio feito à mão não volta para a fila do bot. O site termina o que já começou."""
    with _trava:
        dados = _ler()
        abertas = [r for c, r in dados.items() if c.startswith(AVULSA) and not r.get("fechado")]
        for r in abertas:
            r["fechado"] = True
        if abertas:
            _gravar(dados)


AVULSA = "avulsa-"


def codigo_avulso() -> str:
    return AVULSA + secrets.token_hex(6)


def _enviado(registro: dict) -> int:
    return sum(p["amount"] if p.get("estado") == "SUCCESS" else p.get("saiu", 0) for p in registro["partes"])


def entregar(codigo: str, nick: str, quantidade: int, *, ao_sair=None, esperar: float = 0.0,
             avisar=None, loja_market: bool = False) -> tuple[str, list[Path]]:
    """Entrega completa. `ao_sair(total)` recebe tudo o que esta entrega já enviou. Levanta DestinatarioLimitado ou EnvioErro, com o que já saiu no texto.

    `esperar`: segundos segurando o pedido quando falta saldo, estoque ou chave (pedido já pago)."""
    from registro import passo

    registro = _registro(codigo, nick, quantidade)
    if not registro["partes"] and "market" not in registro:
        registro["market"] = loja_market and market_ativo()
        if registro["market"]:
            registro["rodada"] = secrets.token_hex(16)
        _salvar(codigo, registro)
    if registro["nick"].casefold() != nick.casefold():
        raise EnvioErro("Há outra entrega aberta com este código. Nada foi enviado.")
    limite, avisado, repetiu = time.monotonic() + esperar, False, False
    while True:
        problema = None
        if _sem_volta(registro) is None:
            try:
                _criar_partes(codigo, registro)
            except ApiErro as exc:
                problema = exc
        falhou = _acompanhar(codigo, registro, ao_sair, refazer_ja=not repetiu)
        falhou = _sem_volta(registro) or falhou
        if falhou is not None:
            if falhou["motivo"] == "DESTINATARIO":
                enviado = _enviado(registro)
                _terminar(codigo, registro)
                if not any(p.get("incerto") for p in registro["partes"]):
                    raise DestinatarioLimitado(nick, registro["total"] - enviado, enviado=enviado)
                raise EnvioErro(_texto_da_falha(registro, falhou))
            if falhou["motivo"] == "FALHA" and not falhou.get("incerto") and not repetiu:
                repetiu = True  # nada saiu: uma tentativa nova, com outro código
                passo(f"Delivery: {falhou['erro'][:200]} Nada saiu. Tentando mais uma vez.")
                continue
            _terminar(codigo, registro)
            raise EnvioErro(_texto_da_falha(registro, falhou))
        if problema is None:
            if _enviado(registro) < registro["total"]:
                continue  # parou no meio antes de reiniciar: pede o que ainda falta
            break
        if not problema.recuperavel or time.monotonic() >= limite:
            _terminar(codigo, registro)
            enviado = _enviado(registro)
            ja = f"Já saíram {enviado} Robux. Faltam {registro['total'] - enviado}. " if enviado else ""
            raise EnvioErro(f"{ja}{str(problema).rstrip('.')}." + ("" if enviado else " Nada foi enviado.")) from problema
        if not avisado:
            avisado = True
            passo(f"Delivery: entrega para @{nick} esperando. {problema}")
            if avisar:
                avisar(str(problema))
        time.sleep(30)
    _terminar(codigo, registro)
    return f"Enviei {registro['total']} Robux para {nick}.", comprovantes(codigo, ESPERA_COMPROVANTE)


def _terminar(codigo: str, registro: dict) -> None:
    if registro["fim"] is None:
        saiu = _enviado(registro)
        erro = next((p.get("erro") for p in reversed(registro["partes"]) if p.get("erro")), "")
        if saiu:
            _historico(registro["nick"], saiu, True, "")
        if saiu < registro["total"]:
            _historico(registro["nick"], registro["total"] - saiu, False, erro)
    registro["fim"] = time.time()
    _salvar(codigo, registro)
    esquecer()


def _historico(nick: str, quantidade: int, enviado: bool, mensagem: str) -> None:
    linha = {"nick": nick, "quantidade": quantidade, "enviado": enviado, "mensagem": mensagem or "",
             "quando": datetime.now().isoformat(timespec="seconds"), "via": "delivery"}
    try:
        with (PASTA_LOGS / "envios.jsonl").open("a", encoding="utf-8") as arquivo:
            arquivo.write(json.dumps(linha, ensure_ascii=False) + "\n")
    except OSError:
        log.warning("não gravei a entrega de @%s no histórico.", nick)


def _texto_da_falha(registro: dict, falhou: dict) -> str:
    enviado = _enviado(registro)
    ja = f"Já saíram {enviado} Robux. Faltam {registro['total'] - enviado}. " if enviado else ""
    erro = re.sub(r"J[aá] sa[ií]ram \d+ Robux\.\s*(Faltam \d+\.)?\s*", "", falhou.get("erro") or "A entrega falhou no SMK automations.")
    if falhou.get("incerto"):
        return f"{ja}RESULTADO INCERTO: estes {falhou['amount']} Robux podem ter saído. Confira no site antes de reenviar. {erro}"
    return f"{ja}{erro}".strip()


# ---------------------------------------------------------------- comprovantes


def comprovantes(codigo: str, esperar: float = 0.0) -> list[Path]:
    """Baixa os prints da entrega. O site tira o print depois de enviar, então pode demorar."""
    fim = time.monotonic() + esperar
    while True:
        with _trava:
            registro = _ler().get(codigo) or {}
        ids = [p["task"] for p in registro.get("partes", []) if p.get("estado") == "SUCCESS"]
        arquivos: list[Path] = []
        prontas = 0
        for tid in ids:
            try:
                recibos = (_consultar(tid) or {}).get("receipts") or []
            except ApiErro:
                continue
            baixados = [a for a in (_baixar(tid, i, r) for i, r in enumerate(recibos)) if a]
            prontas += bool(baixados)
            arquivos += baixados
        if (ids and prontas == len(ids)) or time.monotonic() >= fim:
            return arquivos
        time.sleep(PAUSA)


def _baixar(tid: str, indice: int, recibo: dict) -> Path | None:
    """Só do próprio site. Grava em PNG com o nome que a loja reconhece."""
    import hashlib
    import io

    from PIL import Image

    numero = int(hashlib.sha256(f"{tid}:{recibo.get('id') or indice}".encode()).hexdigest()[:14], 16)
    destino = PASTA_LOGS / f"transacoes-{numero}.png"
    if destino.exists():
        return destino
    caminho = urllib.parse.urlsplit(str(recibo.get("url") or "")).path
    if not re.fullmatch(r"/api/receipts/[\w-]+/[\w-]+\.(png|jpg)", caminho):
        return None
    try:
        # Sem o nome do programa, o Cloudflare do site responde 403.
        pedido = urllib.request.Request(f"{_site()}{caminho}", headers={"User-Agent": "SmokingSender"})
        with urllib.request.urlopen(pedido, timeout=30) as r:
            dados = r.read(12 * 1024 * 1024)
        PASTA_LOGS.mkdir(parents=True, exist_ok=True)
        with Image.open(io.BytesIO(dados)) as imagem:
            imagem.convert("RGB").save(destino, "PNG")
        return destino
    except Exception as exc:  # noqa: BLE001 - sem o print a entrega continua certa
        log.info("comprovante da entrega %s: %s", tid, type(exc).__name__)
        return None
