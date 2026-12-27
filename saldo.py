"""Carteira dos clientes, em reais e em Robux: depósito por PIX, compra com a carteira,
Robux de entrega que não saiu e ajuste do dono.

Reais em centavos; Robux em unidades. Cada mudança entra no extrato com um motivo. Uma `ref` repetida
não credita de novo (o mesmo PIX ou a mesma devolução nunca entram duas vezes).
"""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import gateways
import precos
from fluxo import EnvioErro

ARQUIVO = Path(__file__).resolve().parent / "dados" / "saldo.json"
PRAZO_DEPOSITO = 15 * 60
VIGIAR_ATRASADO = 24 * 3600
MAXIMO_EXTRATO = 5000

_trava = threading.RLock()
_dados: dict | None = None


@dataclass
class Deposito:
    id: str
    cliente_id: int
    cliente_nome: str
    valor_centavos: int      # o que entra no saldo (ou o preço dos Robux)
    taxa_centavos: int       # taxa do PIX, paga junto
    robux: int = 0           # > 0: depósito em Robux (entra na carteira em Robux)
    estado: str = "aguardando"  # aguardando | pago | expirado | problema
    pix_id: str = ""
    copia_e_cola: str = ""
    qr_base64: str = ""
    criado: float = field(default_factory=time.time)
    expira: float = 0.0
    ultima_consulta: float = 0.0
    pago_em: float = 0.0
    pagador: str = ""
    observacao: str = ""

    @property
    def total_centavos(self) -> int:
        return self.valor_centavos + self.taxa_centavos

    @property
    def qr_png(self) -> bytes:
        return base64.b64decode(self.qr_base64) if self.qr_base64 else b""


def _ler() -> dict:
    global _dados
    if _dados is None:
        dados = {"contas": {}, "robux": {}, "extrato": [], "depositos": {}}
        try:
            bruto = json.loads(ARQUIVO.read_text(encoding="utf-8"))
            if isinstance(bruto, dict):
                dados["contas"] = {str(k): int(v) for k, v in (bruto.get("contas") or {}).items()}
                dados["robux"] = {str(k): int(v) for k, v in (bruto.get("robux") or {}).items()}
                dados["extrato"] = list(bruto.get("extrato") or [])
                for chave, dep in (bruto.get("depositos") or {}).items():
                    try:
                        dados["depositos"][chave] = Deposito(**dep)
                    except TypeError:
                        continue
        except (OSError, ValueError):
            pass
        _dados = dados
    return _dados


def _salvar() -> None:
    dados = _ler()
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    temporario = ARQUIVO.with_suffix(".tmp")
    temporario.write_text(
        json.dumps(
            {
                "contas": dados["contas"],
                "robux": dados["robux"],
                "extrato": dados["extrato"][-MAXIMO_EXTRATO:],
                "depositos": {k: asdict(v) for k, v in dados["depositos"].items()},
            },
            ensure_ascii=False,
            indent=1,
        ),
        encoding="utf-8",
    )
    temporario.replace(ARQUIVO)


# ---------------------------------------------------------------- saldo


def ver(cliente_id: int) -> int:
    """Saldo em reais (centavos)."""
    with _trava:
        return int(_ler()["contas"].get(str(cliente_id), 0))


def ver_robux(cliente_id: int) -> int:
    """Robux na carteira."""
    with _trava:
        return int(_ler()["robux"].get(str(cliente_id), 0))


def ja_lancado(ref: str) -> bool:
    if not ref:
        return False
    with _trava:
        return any(item.get("ref") == ref for item in _ler()["extrato"])


def texto_valor(valor: int, moeda: str = "reais") -> str:
    if moeda == "robux":
        return f"{valor:,} Robux".replace(",", ".")
    return precos.reais(valor / 100)


def _lancar(cliente_id: int, delta: int, motivo: str, ref: str, moeda: str = "reais") -> int:
    dados = _ler()
    chave = str(cliente_id)
    conta = dados["robux" if moeda == "robux" else "contas"]
    atual = int(conta.get(chave, 0))
    novo = atual + int(delta)
    if novo < 0:
        raise EnvioErro(f"Saldo insuficiente na carteira. Você tem {texto_valor(atual, moeda)}.")
    conta[chave] = novo
    dados["extrato"].append(
        {"cliente": chave, "delta": int(delta), "saldo": novo, "moeda": moeda,
         "motivo": motivo[:200], "ref": ref, "quando": time.time()}
    )
    _salvar()
    from registro import passo

    passo(
        f"Carteira: {cliente_id} {'+' if delta >= 0 else '-'}{texto_valor(abs(delta), moeda)} ({motivo}). "
        f"Agora {texto_valor(novo, moeda)}."
    )
    return novo


def creditar(cliente_id: int, centavos: int, motivo: str, ref: str = "") -> int | None:
    """Soma no saldo. Devolve o saldo novo, ou None se essa `ref` já foi lançada."""
    if centavos <= 0:
        raise EnvioErro("O valor precisa ser maior que zero.")
    with _trava:
        if ja_lancado(ref):
            return None
        return _lancar(cliente_id, centavos, motivo, ref)


def debitar(cliente_id: int, centavos: int, motivo: str, ref: str = "") -> int:
    """Tira do saldo. EnvioErro se não tiver o bastante (nada muda)."""
    if centavos <= 0:
        raise EnvioErro("O valor precisa ser maior que zero.")
    with _trava:
        if ref and ja_lancado(ref):
            raise EnvioErro("Esse débito já foi feito.")
        return _lancar(cliente_id, -centavos, motivo, ref)


def creditar_robux(cliente_id: int, robux: int, motivo: str, ref: str = "") -> int | None:
    """Soma Robux na carteira. None se essa `ref` já foi lançada."""
    if robux <= 0:
        raise EnvioErro("A quantidade precisa ser maior que zero.")
    with _trava:
        if ja_lancado(ref):
            return None
        return _lancar(cliente_id, robux, motivo, ref, "robux")


def debitar_robux(cliente_id: int, robux: int, motivo: str, ref: str = "") -> int:
    if robux <= 0:
        raise EnvioErro("A quantidade precisa ser maior que zero.")
    with _trava:
        if ref and ja_lancado(ref):
            raise EnvioErro("Esse débito já foi feito.")
        return _lancar(cliente_id, -robux, motivo, ref, "robux")


def ajustar_robux(cliente_id: int, robux: int, motivo: str) -> int:
    if not robux:
        raise EnvioErro("Informe uma quantidade diferente de zero.")
    with _trava:
        atual = ver_robux(cliente_id)
        if atual + robux < 0:
            raise EnvioErro(f"A carteira tem {texto_valor(atual, 'robux')}. Não dá para tirar mais que isso.")
        return _lancar(cliente_id, robux, motivo, f"ajuste:{secrets.token_hex(4)}", "robux")


def ajustar(cliente_id: int, centavos: int, motivo: str) -> int:
    """Ajuste do dono (+ ou -). Não deixa ficar negativo."""
    if not centavos:
        raise EnvioErro("Informe um valor diferente de zero.")
    with _trava:
        atual = ver(cliente_id)
        if atual + centavos < 0:
            raise EnvioErro(f"O saldo é {precos.reais(atual / 100)}. Não dá para tirar mais que isso.")
        return _lancar(cliente_id, centavos, motivo, f"ajuste:{secrets.token_hex(4)}")


def extrato(cliente_id: int, limite: int = 10) -> list[dict]:
    with _trava:
        itens = [i for i in _ler()["extrato"] if i.get("cliente") == str(cliente_id)]
    return list(reversed(itens[-limite:]))


def total_em_saldo() -> tuple[int, int]:
    """(soma de todos os saldos, quantos clientes têm saldo)."""
    with _trava:
        valores = [v for v in _ler()["contas"].values() if v > 0]
    return sum(valores), len(valores)


def total_robux() -> tuple[int, int]:
    """(Robux guardados nas carteiras, quantos clientes têm Robux)."""
    with _trava:
        valores = [v for v in _ler()["robux"].values() if v > 0]
    return sum(valores), len(valores)


# ---------------------------------------------------------------- depósito por PIX


def _limites() -> tuple[int, int]:
    import personalizar

    return int(personalizar.saldo_opcao("deposito_minimo")), int(personalizar.saldo_opcao("deposito_maximo"))


def criar_deposito(cliente_id: int, cliente_nome: str, valor_centavos: int = 0, robux: int = 0) -> Deposito:
    """Depósito em reais (`valor_centavos`) ou em Robux (`robux`, cobrado pela tabela de preços)."""
    minimo, maximo = _limites()
    if robux:
        import loja

        menor = max(loja.ENVIO_MINIMO, precos.carregar().minimo_robux)
        if robux < menor:
            raise EnvioErro(f"O depósito mínimo é de {menor} Robux.")
        livre = loja.disponivel()
        if robux > livre:
            raise EnvioErro(f"A loja tem {livre} Robux disponíveis agora. Deposite até essa quantia.")
        valor_centavos = precos.centavos(precos.preco(robux))
        minimo = 1
    if valor_centavos < minimo:
        raise EnvioErro(f"O depósito mínimo é {precos.reais(minimo / 100)}.")
    if valor_centavos > maximo:
        raise EnvioErro(f"O depósito máximo é {precos.reais(maximo / 100)}.")
    if not gateways.configurado():
        raise EnvioErro("Os pagamentos ainda não foram configurados pela loja.")
    with _trava:
        abertos = [
            d for d in _ler()["depositos"].values()
            if d.cliente_id == cliente_id and d.estado == "aguardando" and time.time() < d.expira
        ]
    if len(abertos) >= 3:
        raise EnvioErro("Você já tem 3 depósitos esperando pagamento. Pague ou espere eles vencerem.")
    taxa = precos.taxa_centavos(valor_centavos)
    deposito = Deposito(
        id="DP-" + secrets.token_hex(3).upper(),
        cliente_id=cliente_id,
        cliente_nome=cliente_nome,
        valor_centavos=valor_centavos,
        taxa_centavos=taxa,
        robux=int(robux or 0),
    )
    cobranca = gateways.criar_pix(deposito.total_centavos, "Robux na carteira" if robux else "Saldo da loja")
    deposito.pix_id = cobranca.id
    deposito.copia_e_cola = cobranca.copia_e_cola
    if isinstance(cobranca.valor_centavos, int) and cobranca.valor_centavos >= deposito.valor_centavos:
        deposito.taxa_centavos = int(cobranca.valor_centavos) - deposito.valor_centavos
    deposito.qr_base64 = base64.b64encode(cobranca.qr_png).decode() if cobranca.qr_png else ""
    deposito.expira = time.time() + PRAZO_DEPOSITO
    deposito.ultima_consulta = time.time()
    with _trava:
        _ler()["depositos"][deposito.id] = deposito
        _salvar()
    from registro import passo

    em_robux = f" ({robux} Robux)" if robux else ""
    passo(
        f"Carteira: depósito {deposito.id} de {cliente_nome} ({cliente_id}): "
        f"{precos.reais(valor_centavos / 100)}{em_robux} + {precos.reais(taxa / 100)} de taxa, PIX {cobranca.id}."
    )
    return deposito


def obter_deposito(deposito_id: str) -> Deposito | None:
    with _trava:
        return _ler()["depositos"].get(deposito_id)


def para_vigiar() -> list[str]:
    agora = time.time()
    with _trava:
        return [
            d.id for d in _ler()["depositos"].values()
            if d.pix_id and not d.pago_em
            and (d.estado == "aguardando" or (d.estado == "expirado" and agora - d.criado < VIGIAR_ATRASADO))
        ]


def verificar_deposito(deposito_id: str, *, forcar: bool = False) -> tuple[Deposito, bool]:
    """Consulta o PIX do depósito. Devolve (depósito, acabou_de_pagar). Pago credita o saldo."""
    deposito = obter_deposito(deposito_id)
    if deposito is None:
        raise EnvioErro("Depósito não encontrado.")
    if deposito.pago_em or not deposito.pix_id:
        return deposito, False
    intervalo = gateways.intervalo_consulta() if deposito.estado == "aguardando" else max(61, gateways.intervalo_consulta())
    if not forcar and time.time() - deposito.ultima_consulta < intervalo:
        return deposito, False
    with _trava:
        deposito.ultima_consulta = time.time()
        _salvar()
    dados = gateways.consultar(deposito.pix_id)
    with _trava:
        if deposito.pago_em:
            return deposito, False
        if dados["status"] == "paid":
            deposito.pago_em = time.time()
            deposito.pagador = str(dados.get("pagador") or "")
            pago = int(dados.get("valor_centavos") or deposito.total_centavos)
            credito = deposito.valor_centavos
            if pago != deposito.total_centavos:
                credito = max(0, pago - deposito.taxa_centavos)
                deposito.observacao = f"Valor pago ({pago}) diferente do PIX ({deposito.total_centavos})."
            deposito.estado = "pago" if credito == deposito.valor_centavos else "problema"
            _salvar()
            if deposito.robux and deposito.estado == "pago":
                creditar_robux(
                    deposito.cliente_id, deposito.robux, f"Depósito {deposito.id} por PIX", ref=f"deposito:{deposito.id}"
                )
            elif credito > 0:
                # valor diferente num depósito em Robux: o que entrou fica em reais
                creditar(deposito.cliente_id, credito, f"Depósito {deposito.id} por PIX", ref=f"deposito:{deposito.id}")
            return deposito, True
        if deposito.estado == "aguardando" and time.time() > deposito.expira:
            deposito.estado = "expirado"
            _salvar()
    return deposito, False


def expirar_vencidos() -> list[Deposito]:
    vencidos = []
    with _trava:
        for d in _ler()["depositos"].values():
            if d.estado == "aguardando" and time.time() > d.expira + 60:
                d.estado = "expirado"
                vencidos.append(d)
        if vencidos:
            _salvar()
    return vencidos
