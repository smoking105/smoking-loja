"""Pedidos da loja: estoque com reserva, PIX e entrega pela fila do bot.

Estados do pedido:
  aguardando  PIX criado, Robux reservados, esperando o pagamento
  expirado    passou o prazo sem pagar (reserva solta; o PIX ainda é vigiado por 24 h)
  cancelado   o cliente desistiu (reserva solta; o PIX ainda é vigiado por 24 h)
  pago        pagamento confirmado, itens indo para a fila de envio
  entregue    todos os itens enviados
  problema    pago, mas algo deu errado (sem estoque, valor diferente, envio falhou):
              o dono é avisado para resolver à mão

O estoque disponível é o que as contas com Plus podem enviar agora (mesma regra do
plano: saldo >= 10 e limite do dia) menos o que já está reservado em pedidos.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import precos
import gateways
import entrega_api
from fluxo import ENVIO_MINIMO, EnvioErro

ARQUIVO = Path(__file__).resolve().parent / "dados" / "pedidos.json"
CUPONS = ARQUIVO.with_name("cupons.json")
ENVIOS = Path(__file__).resolve().parent / "logs" / "envios.jsonl"  # cada transferência feita
PRAZO_PAGAMENTO = 15 * 60  # o QR vale 15 min para o cliente
VIGIAR_ATRASADO = 24 * 3600  # depois disso, PIX não pago deixa de ser consultado
INTERVALO_ATRASADO = 61  # pedidos expirados/cancelados também: a cada 61 s (limite da PushinPay)
MAXIMO_ITENS = 10

ATIVOS = ("aguardando", "pago")
FINAIS = ("entregue", "problema")

_trava = threading.RLock()
_pedidos: dict[str, "Pedido"] | None = None
_cache_estoque = {"quando": 0.0, "lido": 0.0, "total": 0, "contas": 0}


@dataclass
class Item:
    usuario: str
    exibicao: str
    foto: str
    quantidade: int
    estado: str = "pendente"  # pendente | na_fila | enviando | entregue | carteira | falhou
    # carteira = a Roblox não deixou entregar e o que faltava virou Robux na carteira do cliente
    mensagem: str = ""
    enviado: int = 0  # Robux deste item que já saíram (entrega parcial)
    antes: int = 0  # quanto já tinha saído quando a entrega atual começou
    comprovantes: list[str] = field(default_factory=list)  # prints da transferência, em logs/

    @property
    def falta(self) -> int:
        return max(0, self.quantidade - self.enviado)


@dataclass
class Pedido:
    id: str
    cliente_id: int
    cliente_nome: str
    itens: list[Item]
    robux_total: int
    k: str
    valor_centavos: int
    estado: str = "aguardando"
    pix_id: str = ""
    copia_e_cola: str = ""
    qr_base64: str = ""
    criado: float = field(default_factory=time.time)
    expira: float = 0.0
    ultima_consulta: float = 0.0
    pago_em: float = 0.0
    pagador: str = ""
    observacao: str = ""
    cliente_foto: str = ""
    topico_id: int = 0  # tópico do servidor onde a compra é atendida
    cupom: str = ""
    desconto_centavos: int = 0
    # Gravados na criação: mudar o cupom ou a porcentagem depois não mexe em venda já feita.
    divulgador_id: int = 0
    comissao_base: int = 0  # Robux menos o desconto, sem a taxa do PIX
    comissao_centavos: int = 0
    comissao_avisada: bool = False

    @property
    def qr_png(self) -> bytes:
        return base64.b64decode(self.qr_base64) if self.qr_base64 else b""

    def robux_pendentes(self) -> int:
        return sum(
            i.falta for i in self.itens
            if i.estado in ("pendente", "na_fila", "enviando", "aguardando_nick")
        )

    def resumo(self) -> dict:
        dados = asdict(self)
        dados.pop("qr_base64", None)
        dados.pop("copia_e_cola", None)
        dados["valor"] = precos.reais(self.valor_centavos / 100)
        return dados


# ---------------------------------------------------------------- arquivo


def _carregar() -> dict[str, Pedido]:
    global _pedidos
    if _pedidos is None:
        pedidos = {}
        try:
            dados = json.loads(ARQUIVO.read_text(encoding="utf-8-sig"))
            if not isinstance(dados, list):
                raise ValueError("o arquivo deve conter uma lista de pedidos")
            for bruto in dados:
                itens = [Item(**i) for i in bruto["itens"]]
                pedido = Pedido(**{**bruto, "itens": itens})
                if pedido.id in pedidos:
                    raise ValueError("há IDs de pedido duplicados")
                pedidos[pedido.id] = pedido
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError, KeyError) as exc:
            raise EnvioErro(f"Não foi possível carregar {ARQUIVO.name}: {exc}. O arquivo foi preservado.") from exc
        _pedidos = pedidos
    return _pedidos


def _salvar() -> None:
    ARQUIVO.parent.mkdir(exist_ok=True)
    temporario = ARQUIVO.with_suffix(".tmp")
    # A reserva provisória fica em memória até o gateway devolver o PIX.
    temporario.write_text(
        json.dumps(
            [asdict(p) for p in _carregar().values() if p.estado != "aguardando" or p.pix_id],
            ensure_ascii=False, indent=1,
        ),
        encoding="utf-8",
    )
    temporario.replace(ARQUIVO)  # troca atômica: nunca fica meio arquivo


def obter(pedido_id: str) -> Pedido | None:
    with _trava:
        return _carregar().get(pedido_id)


@dataclass
class Cupom:
    codigo: str
    pontos: int  # centésimos de ponto percentual
    limite: int | None
    expira: float = 0
    ativo: bool = True
    criado: float = 0
    por_cliente: int | None = None  # quantas vezes a mesma pessoa pode usar
    divulgador_id: int = 0
    comissao_pontos: int | None = None  # None = a porcentagem do divulgador

    @property
    def percentual(self) -> str:
        return f"{Decimal(self.pontos) / 100:f}".replace(".", ",") + "%"


def _ler_cupons() -> dict[str, Cupom]:
    try:
        dados = json.loads(CUPONS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    return {dado["codigo"]: Cupom(**dado) for dado in dados}


def _salvar_cupons(cupons: dict[str, Cupom]) -> None:
    CUPONS.parent.mkdir(exist_ok=True)
    temporario = CUPONS.with_suffix(".tmp")
    temporario.write_text(
        json.dumps([asdict(c) for c in cupons.values()], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporario.replace(CUPONS)


def _pontos_do_desconto(percentual: Decimal | float, divulgador_id: int) -> int:
    pontos = Decimal(str(percentual)) * 100
    if pontos.is_finite() and pontos == 0 and divulgador_id:
        return 0  # código que só marca de quem veio a venda
    if not pontos.is_finite() or not 1 <= pontos <= 9999 or pontos != int(pontos):
        raise EnvioErro(
            "Informe um desconto de 0,01% a 99,99%, com até duas casas decimais. "
            "Desconto 0 só vale em cupom de divulgador."
        )
    return int(pontos)


def _conferir_limites(usos: int | None, dias: int | None, por_cliente: int | None) -> None:
    if any(n is not None and n < 1 for n in (usos, dias, por_cliente)):
        raise EnvioErro("A quantidade de usos e a validade devem ser maiores que zero.")


def criar_cupom(
    codigo: str, percentual: Decimal | float, usos: int | None = None, dias: int | None = None,
    *, por_cliente: int | None = None, divulgador_id: int = 0,
) -> Cupom:
    codigo = codigo.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{1,31}", codigo):
        raise EnvioErro("Use de 2 a 32 letras sem acento, números, hífens ou sublinhados. Comece com letra ou número.")
    pontos = _pontos_do_desconto(percentual, divulgador_id)
    _conferir_limites(usos, dias, por_cliente)
    with _trava:
        cupons = _ler_cupons()
        if codigo in cupons:
            raise EnvioErro("Já existe um cupom com esse código.")
        cupom = Cupom(
            codigo, pontos, usos, time.time() + dias * 86400 if dias else 0,
            criado=time.time(), por_cliente=por_cliente, divulgador_id=int(divulgador_id),
        )
        cupons[codigo] = cupom
        _salvar_cupons(cupons)
        return cupom


def definir_cupom_ativo(codigo: str, ativo: bool) -> Cupom:
    with _trava:
        cupons = _ler_cupons()
        cupom = cupons.get(codigo.strip().upper())
        if cupom is None:
            raise EnvioErro("Cupom não encontrado.")
        cupom.ativo = ativo
        _salvar_cupons(cupons)
        return cupom


def obter_cupom(codigo: str) -> Cupom | None:
    with _trava:
        return _ler_cupons().get(codigo.strip().upper())


def _mudar_cupom(codigo: str, mudar) -> Cupom:
    with _trava:
        cupons = _ler_cupons()
        cupom = cupons.get(codigo.strip().upper())
        if cupom is None:
            raise EnvioErro("Cupom não encontrado.")
        mudar(cupom)
        _salvar_cupons(cupons)
        return cupom


def editar_cupom(
    codigo: str, percentual: Decimal | float, usos: int | None, dias: int | None, por_cliente: int | None,
    *, manter_validade: bool = False,
) -> Cupom:
    """Vale para os próximos pedidos. `dias` conta a partir de agora."""
    _conferir_limites(usos, dias, por_cliente)

    def mudar(cupom: Cupom) -> None:
        cupom.pontos = _pontos_do_desconto(percentual, cupom.divulgador_id)
        cupom.limite, cupom.por_cliente = usos, por_cliente
        if not manter_validade:
            cupom.expira = time.time() + dias * 86400 if dias else 0

    return _mudar_cupom(codigo, mudar)


def vincular_cupom(codigo: str, divulgador_id: int) -> Cupom:
    """Liga o cupom a um divulgador (0 = nenhum). Venda antiga continua como estava."""

    def mudar(cupom: Cupom) -> None:
        if not divulgador_id and not cupom.pontos:
            raise EnvioErro("Esse cupom tem desconto 0. Coloque um desconto antes de tirar o divulgador.")
        if cupom.divulgador_id != int(divulgador_id):
            cupom.comissao_pontos = None
        cupom.divulgador_id = int(divulgador_id)

    return _mudar_cupom(codigo, mudar)


def comissao_do_cupom(codigo: str, pontos: int | None) -> Cupom:
    """Porcentagem só deste cupom. None volta para a do divulgador."""
    return _mudar_cupom(codigo, lambda cupom: setattr(cupom, "comissao_pontos", pontos))


def apagar_cupom(codigo: str) -> None:
    """Some da lista. Os pedidos e as comissões já feitos com ele continuam."""
    with _trava:
        cupons = _ler_cupons()
        if cupons.pop(codigo.strip().upper(), None) is None:
            raise EnvioErro("Cupom não encontrado.")
        _salvar_cupons(cupons)


def _pedidos_do_cupom(cupom: Cupom) -> list[Pedido]:
    # Código apagado e criado de novo começa do zero.
    return [p for p in _carregar().values() if p.cupom == cupom.codigo and p.criado >= cupom.criado]


def numeros_do_cupom(codigo: str) -> dict:
    """Pedidos pagos, clientes, total pago (com a taxa do PIX), descontos e comissões do cupom."""
    with _trava:
        cupom = _ler_cupons().get(codigo)
        pagos = [p for p in _pedidos_do_cupom(cupom) if p.pago_em] if cupom else []
    return {
        "pagos": len(pagos),
        "clientes": len({p.cliente_id for p in pagos}),
        "vendido": sum(p.valor_centavos for p in pagos),
        "desconto": sum(p.desconto_centavos for p in pagos),
        "comissao": sum(p.comissao_centavos for p in pagos),
    }


def _comissao(cupom: Cupom | None, cliente_id: int, base: int) -> dict:
    """Campos de comissão do pedido. Quem compra com o próprio cupom só leva o desconto."""
    if cupom is None or not cupom.divulgador_id or cupom.divulgador_id == cliente_id:
        return {}
    import comissoes

    pontos = comissoes.pontos_do_cupom(cupom)
    if not pontos:
        return {}
    return {
        "divulgador_id": cupom.divulgador_id,
        "comissao_base": base,
        "comissao_centavos": (base * pontos + 5000) // 10000,
    }


def _contar_cupons() -> dict[str, tuple[int, int]]:
    contagem = {}
    criados = {c.codigo: c.criado for c in _ler_cupons().values()}
    for pedido in _carregar().values():
        if pedido.cupom and pedido.criado >= criados.get(pedido.cupom, 0):
            usados, reservas = contagem.get(pedido.cupom, (0, 0))
            if pedido.pago_em:
                usados += 1
            elif pedido.estado == "aguardando" or precisa_vigiar(pedido):
                reservas += 1
            contagem[pedido.cupom] = usados, reservas
    return contagem


def listar_cupons() -> list[tuple[Cupom, int, int]]:
    with _trava:
        contagem = _contar_cupons()
        return [(cupom, *contagem.get(cupom.codigo, (0, 0))) for cupom in _ler_cupons().values()]


def conferir_cupom(codigo: str, cliente_id: int = 0) -> Cupom:
    with _trava:
        cupom = _ler_cupons().get(codigo.strip().upper())
        if cupom is None or not cupom.ativo:
            raise EnvioErro("Cupom inválido ou desativado.")
        if cupom.expira and cupom.expira <= time.time():
            raise EnvioErro("Esse cupom expirou.")
        if cupom.limite is not None:
            usados, reservas = _contar_cupons().get(cupom.codigo, (0, 0))
            if usados + reservas >= cupom.limite:
                raise EnvioErro("Esse cupom está sem usos disponíveis.")
        if cupom.por_cliente is not None and cliente_id:
            meus = [p for p in _pedidos_do_cupom(cupom) if p.cliente_id == cliente_id]
            pagos = sum(1 for p in meus if p.pago_em)
            # PIX cancelado ou vencido ainda pode ser pago por 24 h: segura a vez.
            abertos = sum(1 for p in meus if not p.pago_em and (p.estado == "aguardando" or precisa_vigiar(p)))
            if pagos >= cupom.por_cliente:
                raise EnvioErro("Você já usou esse cupom o máximo de vezes.")
            if pagos + abertos >= cupom.por_cliente:
                raise EnvioErro("Você tem um PIX recente com esse cupom. Pague esse PIX, ou o cupom libera em até 24 horas.")
        return cupom


def do_cliente(cliente_id: int, limite: int = 10) -> list[Pedido]:
    with _trava:
        lista = [p for p in _carregar().values() if p.cliente_id == cliente_id]
    return sorted(lista, key=lambda p: -p.criado)[:limite]


def recentes(limite: int | None = 100) -> list[Pedido]:
    with _trava:
        return sorted(_carregar().values(), key=lambda p: -p.criado)[:limite]


@dataclass
class VendaHistorica:
    criado: float
    pago_em: float
    valor_centavos: int
    robux_total: int


def _vendas_para_faturamento() -> list[Pedido | VendaHistorica]:
    # O arquivo recuperado é usado só nos totais. Os pedidos atuais têm prioridade.
    arquivo = ARQUIVO.with_name("faturamento_recuperado.json")
    try:
        recuperadas = json.loads(arquivo.read_text(encoding="utf-8"))
    except FileNotFoundError:
        recuperadas = {}
    with _trava:
        pedidos = _carregar()
        return list(pedidos.values()) + [
            VendaHistorica(**venda) for pedido_id, venda in recuperadas.items() if pedido_id not in pedidos
        ]


def faturamento(dias: int) -> dict:
    """PIX já confirmados nos últimos dias, um ponto por dia, do mais antigo ao de hoje.

    O valor é o que o cliente pagou, já com a taxa do PIX. Dia sem venda entra com zero.
    O período anterior tem o mesmo tamanho e serve para a variação. Cobrança é PIX
    criado no período, pago ou não. Robux soma só o que foi pago.
    """
    dias = max(1, min(int(dias), 366))
    hoje = datetime.now().date()
    inicio = hoje - timedelta(days=dias - 1)
    anterior_inicio = inicio - timedelta(days=dias)
    por_dia = {inicio + timedelta(days=i): [0, 0] for i in range(dias)}
    anterior = [0, 0]
    cobrancas = 0
    robux = 0
    for pedido in _vendas_para_faturamento():
        criado = datetime.fromtimestamp(pedido.criado).date()
        if inicio <= criado <= hoje:
            cobrancas += 1
        if not pedido.pago_em:
            continue
        dia = datetime.fromtimestamp(pedido.pago_em).date()
        if dia in por_dia:
            por_dia[dia][0] += int(pedido.valor_centavos)
            por_dia[dia][1] += 1
            robux += int(pedido.robux_total)
        elif anterior_inicio <= dia < inicio:
            anterior[0] += int(pedido.valor_centavos)
            anterior[1] += 1
    serie = [
        {"iso": dia.isoformat(), "centavos": centavos, "pedidos": quantidade}
        for dia, (centavos, quantidade) in por_dia.items()
    ]
    return {
        "centavos": sum(item["centavos"] for item in serie),
        "pedidos": sum(item["pedidos"] for item in serie),
        "anterior_centavos": anterior[0],
        "anterior_pedidos": anterior[1],
        "cobrancas": cobrancas,
        "robux": robux,
        "dias": serie,
    }


def salvar_pedido(pedido: Pedido) -> None:
    with _trava:
        _carregar()[pedido.id] = pedido
        _salvar()


# ---------------------------------------------------------------- estoque


def codigo_da_entrega(pedido_id: str, indice: int) -> str:
    return f"{pedido_id}:{indice}"


def _estoque_das_contas(forcar: bool = False) -> tuple[int, int]:
    """(Robux que as contas do site podem enviar agora, contas prontas). Cache de 45 s."""
    if forcar or time.time() - _cache_estoque["quando"] > 45:
        try:
            total = entrega_api.estoque(forcar, loja_market=True) if entrega_api.teto_market() else entrega_api.estoque(forcar)
            contas = sum(1 for c in entrega_api.contas() if entrega_api.pode_enviar(c)) if total else 0
        except entrega_api.ApiErro as exc:
            if exc.passageiro and forcar:
                raise EnvioErro("Não consegui conferir o estoque agora. Tente de novo em instantes.") from exc
            if exc.passageiro and time.time() - _cache_estoque["lido"] < 600:
                return _cache_estoque["total"], _cache_estoque["contas"]
            total = contas = 0  # chave recusada ou site fora do ar há tempo: não vende o que não entrega
        else:
            _cache_estoque["lido"] = time.time()
        _cache_estoque.update(quando=time.time(), total=total, contas=contas)
    return _cache_estoque["total"], _cache_estoque["contas"]


def ilimitado() -> bool:
    """Estoque ilimitado (botão da Loja no painel): a loja não barra o carrinho por falta de Robux."""
    return os.environ.get("ESTOQUE_ILIMITADO", "").strip() == "1"


def esquecer_estoque() -> None:
    _cache_estoque["quando"] = 0.0
    entrega_api.esquecer()


reserva_da_fila = lambda: 0  # noqa: E731 - o bot troca pela soma dos envios feitos à mão


def reservado() -> int:
    """Robux que já têm dono: pedidos em aberto, pagos que falharam e envios à mão na fila."""
    with _trava:
        pedidos = sum(p.robux_pendentes() for p in _carregar().values() if p.estado in ATIVOS)
        # Pago e não entregue: o cliente ainda vai receber, então não dá para vender de novo.
        devendo = sum(
            i.falta for p in _carregar().values() if p.estado == "problema" and p.pago_em
            for i in p.itens if i.estado == "falhou"
        )
    return pedidos + devendo + reserva_da_fila()


def nas_contas(forcar: bool = False) -> int:
    """Robux que as contas com Plus podem enviar agora, sem descontar pedido reservado."""
    total, _contas = _estoque_das_contas(forcar)
    return max(0, total)


def disponivel(forcar: bool = False) -> int:
    return max(0, nas_contas(forcar) - reservado())


# ---------------------------------------------------------------- carrinho e pedido


def orcamento_detalhado(itens: list[Item]) -> tuple[int, str, int, int, int]:
    """(Robux, K usado, subtotal, taxa do PIX, total), valores em centavos.
    O K sai do total do carrinho; a taxa do PIX (%, fixa ou as duas) vai para o cliente."""
    total, k, subtotal, taxa, valor, _desconto = orcamento_com_cupom(itens)
    return total, k, subtotal, taxa, valor


def orcamento_com_cupom(
    itens: list[Item], cupom: Cupom | None = None,
) -> tuple[int, str, int, int, int, int]:
    """Robux, K, subtotal antes do cupom, taxa do PIX, total PIX e desconto."""
    total = sum(i.quantidade for i in itens)
    if not total:
        return 0, precos.k_texto(0), 0, 0, 0, 0
    tabela = precos.carregar()
    k = precos.k_para(total, tabela)
    subtotal = precos.centavos(precos.preco(total, tabela))
    desconto = 0
    if cupom and subtotal > 0:
        desconto = min(subtotal - 1, (subtotal * cupom.pontos + 5000) // 10000)
    taxa = precos.taxa_centavos(subtotal - desconto, tabela)
    return total, precos.k_texto(k), subtotal, taxa, subtotal - desconto + taxa, desconto


def orcamento(itens: list[Item]) -> tuple[int, str, int]:
    """(Robux total, K usado, valor a pagar em centavos, já com a taxa do PIX)."""
    total, k, _subtotal, _taxa, valor = orcamento_detalhado(itens)
    return total, k, valor


def validar_carrinho(
    itens: list[Item], forcar_estoque: bool = False, estoque_total: int | None = None
) -> str | None:
    """Motivo para não deixar pagar, ou None se está tudo certo."""
    tabela = precos.carregar()
    if not itens:
        return "O carrinho está vazio."
    if len(itens) > MAXIMO_ITENS:
        return f"No máximo {MAXIMO_ITENS} contas por pedido."
    for item in itens:
        if item.quantidade < max(ENVIO_MINIMO, tabela.minimo_robux):
            return f"@{item.usuario} precisa de pelo menos {max(ENVIO_MINIMO, tabela.minimo_robux)} Robux."
        if item.quantidade > 10000:
            return f"@{item.usuario}: no máximo 10.000 Robux por conta."
    total, _k, valor = orcamento(itens)
    if valor < int(tabela.minimo_reais * 100):
        return f"O pedido mínimo é {precos.reais(tabela.minimo_reais)}."
    if ilimitado():
        return None
    if estoque_total is None:
        livre = disponivel(forcar_estoque)
    else:
        livre = max(0, estoque_total - reservado())
    if total > livre:
        if livre < ENVIO_MINIMO:
            return "Estamos sem Robux no estoque agora. Tente de novo mais tarde."
        return f"Só temos {livre:,} Robux disponíveis agora. Diminua o carrinho.".replace(",", ".")
    return None


def criar_pedido(
    cliente_id: int, cliente_nome: str, itens: list[Item], cliente_foto: str = "", *, cupom: str = "",
) -> Pedido:
    """Confere o estoque, reserva os Robux e cria o PIX. Tudo ou nada.

    As contas são consultadas ANTES da trava (é rede e demora): a trava só cobre a
    conta "estoque - reservado" e a reserva, que levam milissegundos.
    """
    if entrega_api.teto_market():
        entrega_api.disponibilidade_market(entrega_api.teto_market(), itens)
    estoque_total, _contas = _estoque_das_contas(forcar=True)
    with _trava:
        motivo = validar_carrinho(itens, estoque_total=estoque_total)
        if motivo:
            raise EnvioErro(motivo)
        aplicado = conferir_cupom(cupom, cliente_id) if cupom else None
        total, k, subtotal, _taxa, valor, desconto = orcamento_com_cupom(itens, aplicado)
        if aplicado and aplicado.pontos and not desconto:
            raise EnvioErro("O valor do carrinho é baixo demais para esse desconto.")
        pedido = Pedido(
            id="SS-" + secrets.token_hex(3).upper(),
            cliente_id=cliente_id,
            cliente_nome=cliente_nome,
            cliente_foto=cliente_foto if "discordapp.com" in cliente_foto else "",
            itens=[Item(i.usuario, i.exibicao, i.foto, i.quantidade) for i in itens],
            robux_total=total,
            k=k,
            valor_centavos=valor,
            estado="aguardando",
            expira=time.time() + PRAZO_PAGAMENTO,
            cupom=aplicado.codigo if aplicado else "",
            desconto_centavos=desconto,
            **_comissao(aplicado, cliente_id, subtotal - desconto),
        )
        _carregar()[pedido.id] = pedido  # reserva já conta a partir daqui
    try:
        cobranca = gateways.criar_pix(valor, f"{total} Robux")
    except Exception:
        with _trava:
            _carregar().pop(pedido.id, None)
        raise
    with _trava:
        pedido.pix_id = cobranca.id
        pedido.copia_e_cola = cobranca.copia_e_cola
        if isinstance(cobranca.valor_centavos, int) and cobranca.valor_centavos:
            pedido.valor_centavos = int(cobranca.valor_centavos)
        pedido.qr_base64 = base64.b64encode(cobranca.qr_png).decode() if cobranca.qr_png else ""
        pedido.expira = time.time() + PRAZO_PAGAMENTO
        pedido.ultima_consulta = time.time()
        _salvar()
    from registro import passo

    passo(
        f"Loja: pedido {pedido.id} de {cliente_nome} ({cliente_id}): {total} Robux, "
        f"{precos.reais(valor / 100)}, PIX {cobranca.id}."
    )
    return pedido


def criar_pedido_com_saldo(
    cliente_id: int, cliente_nome: str, itens: list[Item], cliente_foto: str = "", *, cupom: str = "",
) -> Pedido:
    """Paga com o saldo da loja: sem PIX e sem a taxa do PIX. Já nasce pago."""
    import saldo

    if entrega_api.teto_market():
        entrega_api.disponibilidade_market(entrega_api.teto_market(), itens)
    estoque_total, _contas = _estoque_das_contas(forcar=True)
    with _trava:
        motivo = validar_carrinho(itens, estoque_total=estoque_total)
        if motivo:
            raise EnvioErro(motivo)
        aplicado = conferir_cupom(cupom, cliente_id) if cupom else None
        total, k, subtotal, _taxa, _valor, desconto = orcamento_com_cupom(itens, aplicado)
        if aplicado and aplicado.pontos and not desconto:
            raise EnvioErro("O valor do carrinho é baixo demais para esse desconto.")
        subtotal -= desconto
        pedido = Pedido(
            id="SS-" + secrets.token_hex(3).upper(),
            cliente_id=cliente_id,
            cliente_nome=cliente_nome,
            cliente_foto=cliente_foto if "discordapp.com" in cliente_foto else "",
            itens=[Item(i.usuario, i.exibicao, i.foto, i.quantidade) for i in itens],
            robux_total=total,
            k=k,
            valor_centavos=subtotal,
            estado="pago",
            pago_em=time.time(),
            pagador="saldo da loja",
            observacao="Pago com saldo.",
            cupom=aplicado.codigo if aplicado else "",
            desconto_centavos=desconto,
            **_comissao(aplicado, cliente_id, subtotal),
        )
        # debita antes de existir o pedido: sem saldo, nada é reservado
        saldo.debitar(cliente_id, subtotal, f"Pedido {pedido.id} ({total} Robux)", ref=f"pedido:{pedido.id}")
        _carregar()[pedido.id] = pedido
        try:
            _salvar()
        except OSError:
            _carregar().pop(pedido.id, None)
            saldo.creditar(cliente_id, subtotal, f"Estorno do pedido {pedido.id}", ref=f"estorno:{pedido.id}")
            raise
    from registro import passo

    passo(
        f"Loja: pedido {pedido.id} de {_nome_curto(cliente_nome)} ({cliente_id}): {total} Robux, "
        f"{precos.reais(subtotal / 100)}, PAGO COM SALDO."
    )
    return pedido


def criar_pedido_com_robux(
    cliente_id: int, cliente_nome: str, itens: list[Item], cliente_foto: str = ""
) -> Pedido:
    """Paga com os Robux da carteira: cada Robux da carteira vira um Robux entregue."""
    import saldo

    if entrega_api.teto_market():
        entrega_api.disponibilidade_market(entrega_api.teto_market(), itens)
    estoque_total, _contas = _estoque_das_contas(forcar=True)
    with _trava:
        motivo = validar_carrinho(itens, estoque_total=estoque_total)
        if motivo:
            raise EnvioErro(motivo)
        total, k, _subtotal, _taxa, _valor = orcamento_detalhado(itens)
        pedido = Pedido(
            id="SS-" + secrets.token_hex(3).upper(),
            cliente_id=cliente_id,
            cliente_nome=cliente_nome,
            cliente_foto=cliente_foto if "discordapp.com" in cliente_foto else "",
            itens=[Item(i.usuario, i.exibicao, i.foto, i.quantidade) for i in itens],
            robux_total=total,
            k=k,
            valor_centavos=0,
            estado="pago",
            pago_em=time.time(),
            pagador="Robux da carteira",
            observacao="Pago com Robux da carteira.",
        )
        saldo.debitar_robux(cliente_id, total, f"Pedido {pedido.id}", ref=f"pedido:{pedido.id}")
        _carregar()[pedido.id] = pedido
        _salvar()
    from registro import passo

    passo(f"Loja: pedido {pedido.id} de {_nome_curto(cliente_nome)} ({cliente_id}): {total} Robux, PAGO COM A CARTEIRA.")
    return pedido


def _nome_curto(nome: str) -> str:
    return (nome or "cliente")[:60]


def gasto_do_cliente(cliente_id: int) -> tuple[int, int]:
    """(centavos gastos em pedidos entregues, quantos pedidos entregues)."""
    with _trava:
        entregues = [
            p for p in _carregar().values() if p.cliente_id == cliente_id and p.estado == "entregue"
        ]
    return sum(p.valor_centavos for p in entregues), len(entregues)


def compradores() -> list[int]:
    """Clientes com pelo menos um pedido entregue."""
    with _trava:
        return sorted({p.cliente_id for p in _carregar().values() if p.estado == "entregue"})


def cancelar(pedido_id: str, cliente_id: int) -> Pedido:
    with _trava:
        pedido = _carregar().get(pedido_id)
        if pedido is None or pedido.cliente_id != cliente_id:
            raise EnvioErro("Pedido não encontrado.")
        if pedido.estado != "aguardando":
            raise EnvioErro("Esse pedido não pode mais ser cancelado.")
        pedido.estado = "cancelado"
        _salvar()
        return pedido


# ---------------------------------------------------------------- pagamento


def pode_consultar(pedido: Pedido) -> float:
    """Segundos que faltam para poder consultar a PushinPay de novo (0 = pode)."""
    intervalo = gateways.intervalo_consulta()
    if pedido.estado in ("expirado", "cancelado"):
        intervalo = max(intervalo, INTERVALO_ATRASADO)
    return max(0.0, pedido.ultima_consulta + intervalo - time.time())


def precisa_vigiar(pedido: Pedido) -> bool:
    if pedido.pago_em or not pedido.pix_id:
        # já pago (ex.: cancelado depois na espera de outro nick) ou pago com saldo
        return False
    if pedido.estado == "aguardando":
        return True
    return pedido.estado in ("expirado", "cancelado") and time.time() - pedido.criado < VIGIAR_ATRASADO


def verificar(pedido_id: str, *, forcar: bool = False) -> tuple[Pedido, bool]:
    """Consulta a PushinPay (no máximo 1x por minuto). Devolve (pedido, acabou_de_pagar)."""
    pedido = obter(pedido_id)
    if pedido is None:
        raise EnvioErro("Pedido não encontrado.")
    if not pedido.pix_id or not precisa_vigiar(pedido):
        return pedido, False
    if pode_consultar(pedido) > 0 and not forcar:
        return pedido, False
    with _trava:
        pedido.ultima_consulta = time.time()
        _salvar()
    dados = gateways.consultar(pedido.pix_id)
    from registro import passo

    # Pago depois de expirar: o estoque é conferido ANTES da trava (consulta de rede).
    estoque_total = None
    if dados["status"] == "paid" and pedido.estado in ("expirado", "cancelado"):
        estoque_total, _contas = _estoque_das_contas(forcar=True)
    with _trava:
        if dados["status"] == "paid":
            if pedido.estado not in ("aguardando", "expirado", "cancelado"):
                return pedido, False  # já tratado por outra verificação
            atrasado = pedido.estado != "aguardando"
            pedido.pago_em = time.time()
            pedido.pagador = str(dados.get("pagador") or "")
            if dados["valor_centavos"] and dados["valor_centavos"] != pedido.valor_centavos:
                pedido.estado = "problema"
                pedido.observacao = (
                    f"Valor pago ({dados['valor_centavos']}) diferente do pedido ({pedido.valor_centavos})."
                )
            elif (
                atrasado
                and not ilimitado()
                and pedido.robux_total > max(0, (estoque_total or 0) - reservado())
            ):
                pedido.estado = "problema"
                pedido.observacao = "Pago depois de expirar e não há estoque para entregar."
            else:
                pedido.estado = "pago"
            _salvar()
            passo(f"Loja: pedido {pedido.id} PAGO ({pedido.estado}). Pagador: {pedido.pagador}.")
            return pedido, True
        if pedido.estado == "aguardando" and time.time() > pedido.expira:
            pedido.estado = "expirado"
            _salvar()
            passo(f"Loja: pedido {pedido.id} expirou sem pagamento.")
        elif dados["status"] in ("canceled", "expired") and pedido.estado == "aguardando":
            pedido.estado = "expirado"
            _salvar()
    return pedido, False


def para_vigiar() -> list[str]:
    """Pedidos cuja vez de consultar já chegou."""
    with _trava:
        return [p.id for p in _carregar().values() if p.pix_id and precisa_vigiar(p) and pode_consultar(p) == 0]


def expirar_vencidos() -> list[Pedido]:
    """Solta a reserva dos PIX que passaram do prazo (sem consultar a PushinPay)."""
    vencidos = []
    with _trava:
        for p in _carregar().values():
            if p.estado == "aguardando" and time.time() > p.expira + 60:
                p.estado = "expirado"
                vencidos.append(p)
        if vencidos:
            _salvar()
    return vencidos


# ---------------------------------------------------------------- entrega


def _nome_comprovante(arquivo) -> str:
    nome = Path(str(arquivo)).name
    numero = nome[len("transacoes-"):-len(".png")]
    if nome.startswith("transacoes-") and nome.endswith(".png") and numero.isdigit():
        return nome
    return ""


def guardar_comprovantes(pedido_id: str, indice: int, arquivos: list) -> Pedido | None:
    """Guarda o nome dos prints da transferência no item, para o cliente abrir depois."""
    with _trava:
        pedido = _carregar().get(pedido_id)
        if pedido is None or not (0 <= indice < len(pedido.itens)):
            return None
        item = pedido.itens[indice]
        atuais = list(item.comprovantes)
        for arquivo in arquivos:
            nome = _nome_comprovante(arquivo)
            if nome and nome not in atuais:
                atuais.append(nome)
        item.comprovantes = atuais[-8:]
        _salvar()
        return pedido


def registrar_saida(pedido_id: str, indice: int, total: int) -> None:
    """`total` = tudo o que a entrega atual já enviou. Repetir a chamada não soma de novo."""
    with _trava:
        pedido = _carregar().get(pedido_id)
        if pedido is None:
            return
        item = pedido.itens[indice]
        item.enviado = min(item.quantidade, max(item.enviado, item.antes + int(total)))
        _salvar()


def marcar_item(pedido_id: str, indice: int, estado: str, mensagem: str = "") -> Pedido | None:
    with _trava:
        pedido = _carregar().get(pedido_id)
        if pedido is None:
            return None
        item = pedido.itens[indice]
        if estado == "enviando":
            # Entrega retomada depois de reiniciar continua a mesma conta.
            if not entrega_api.em_andamento(codigo_da_entrega(pedido_id, indice)):
                item.antes = item.enviado
        elif estado in ("falhou", "aguardando_nick", "carteira"):
            # Parte que já saiu antes da recusa não pode ser enviada de novo.
            item.enviado = min(item.quantidade, max(item.enviado, item.antes + ja_sairam(mensagem)))
        elif estado == "entregue":
            item.enviado = item.quantidade
        if estado == "carteira" and item.falta == 0:
            estado = "entregue"
        item.estado, item.mensagem = estado, mensagem[:500]
        if estado == "carteira":
            _para_carteira(pedido, indice)
        _fechar_se_acabou(pedido)
        _salvar()
        if estado in FINAIS:
            entrega_api.fechar(codigo_da_entrega(pedido_id, indice))
            esquecer_estoque()
        return pedido


FINAIS = ("entregue", "falhou", "carteira", "cancelado")


def _fechar_se_acabou(pedido: Pedido) -> None:
    """Todos os itens acabaram: entregue (tudo saiu ou foi para a carteira) ou problema."""
    if pedido.estado != "pago" or not all(i.estado in FINAIS for i in pedido.itens):
        return
    if any(i.estado == "falhou" for i in pedido.itens):
        pedido.estado = "problema"
        pedido.observacao = "Algum envio falhou. Confira e entregue à mão (ou mande para a carteira)."
        return
    pedido.estado = "entregue"
    na_carteira = sum(i.falta for i in pedido.itens if i.estado == "carteira")
    if na_carteira:
        pedido.observacao = f"{na_carteira} Robux foram para a carteira do cliente."


def _para_carteira(pedido: Pedido, indice: int) -> int:
    """Credita na carteira os Robux que não saíram deste item (uma vez só)."""
    import saldo

    item = pedido.itens[indice]
    if item.falta <= 0:
        return 0
    novo = saldo.creditar_robux(
        pedido.cliente_id, item.falta,
        f"Pedido {pedido.id}: @{item.usuario} não pôde receber",
        ref=f"carteira:{pedido.id}:{indice}",
    )
    return item.falta if novo is not None else 0


def falha_certa(mensagem: str) -> bool:
    """A falha prova que nada saiu (o histórico da Roblox não mostra a transferência)."""
    texto = mensagem or ""
    return "INCERTO" not in texto and "não mostra essa transferência" in texto and "Não consegui consultar" not in texto


def para_carteira(pedido_id: str, indice: int | None = None) -> tuple[Pedido, int]:
    """Dono: itens que falharam (já conferidos na Roblox) viram Robux na carteira do cliente."""
    with _trava:
        pedido = _carregar().get(pedido_id)
        if pedido is None:
            raise EnvioErro("Pedido não encontrado.")
        if not pedido.pago_em:
            raise EnvioErro("Esse pedido não foi pago.")
        alvos = [
            i for i, item in enumerate(pedido.itens)
            if item.estado in ("falhou", "aguardando_nick") and (indice is None or i == indice)
        ]
        if not alvos:
            raise EnvioErro("Esse pedido não tem item com falha.")
        total = 0
        for i in alvos:
            item = pedido.itens[i]
            if not item.enviado:
                item.enviado = min(item.quantidade, ja_sairam(item.mensagem))
            item.estado = "carteira" if item.falta else "entregue"
            total += _para_carteira(pedido, i)
        if pedido.estado == "problema":
            pedido.estado = "pago"
        _fechar_se_acabou(pedido)
        _salvar()
        esquecer_estoque()
    from registro import passo

    passo(f"Loja: pedido {pedido.id}: {total} Robux foram para a carteira de {pedido.cliente_id}.")
    return pedido, total


def registrar_entregas_manuais(ids: list[str]) -> list[Pedido]:
    """Encerra pendências já entregues pelo dono, preservando os pedidos pagos."""
    import copy
    with _trava:
        pedidos = []
        for pedido_id in dict.fromkeys(ids):
            pedido = _carregar().get(pedido_id)
            if (
                pedido is None or pedido.estado != "problema" or not pedido.pago_em
                or not any(i.estado == "falhou" for i in pedido.itens)
                or not all(i.estado in FINAIS for i in pedido.itens)
            ):
                raise EnvioErro(f"O pedido {pedido_id} não tem uma reentrega que possa ser cancelada.")
            pedidos.append(pedido)
        anteriores = {p.id: copy.deepcopy(p) for p in pedidos}
        for pedido in pedidos:
            for item in pedido.itens:
                if item.estado == "falhou":
                    item.estado = "entregue"
                    item.enviado = item.quantidade
                    item.mensagem = "Entrega manual confirmada pelo dono."
            pedido.estado = "entregue"
            pedido.observacao = "Entrega manual confirmada. Reentrega cancelada."
        try:
            _salvar()
        except OSError:
            _carregar().update(anteriores)
            raise
        return pedidos


def itens_para_entregar() -> list[tuple[str, int]]:
    """Itens de pedidos pagos que ainda não entraram na fila (também depois de reiniciar)."""
    with _trava:
        return [
            (p.id, i)
            for p in _carregar().values()
            if p.estado == "pago"
            for i, item in enumerate(p.itens)
            if item.estado == "pendente"
        ]


def reabrir(pedido_id: str) -> Pedido:
    """Pedido pago com problema: os itens que falharam voltam para a fila de entrega.

    Use só depois de conferir no histórico da Roblox que esses itens não saíram.
    """
    with _trava:
        pedido = _carregar().get(pedido_id)
        if pedido is None:
            raise EnvioErro("Pedido não encontrado.")
        if pedido.estado != "problema" or not pedido.pago_em:
            raise EnvioErro("Só dá para reentregar pedido pago que ficou com problema.")
        if pedido.observacao.startswith("Valor pago"):
            raise EnvioErro("O valor pago foi diferente do pedido: resolva à mão.")
        reabertos = 0
        for indice, item in enumerate(pedido.itens):
            if item.estado != "falhou":
                continue
            entrega_api.fechar(codigo_da_entrega(pedido_id, indice))
            # pedidos antigos: o parcial só estava escrito na mensagem
            if not item.enviado:
                item.enviado = min(item.quantidade, ja_sairam(item.mensagem))
            if 0 < item.falta < ENVIO_MINIMO:
                raise EnvioErro(
                    f"@{item.usuario}: já saíram {item.enviado} e faltam só {item.falta} Robux. "
                    f"A Roblox não envia menos de {ENVIO_MINIMO}: resolva à mão."
                )
            if item.falta == 0:
                item.estado, item.mensagem = "entregue", ""
                continue
            item.estado, item.mensagem = "pendente", ""
            reabertos += 1
        if not reabertos:
            raise EnvioErro("Esse pedido não tem item com falha.")
        pedido.estado = "pago"
        pedido.observacao = ""
        _salvar()
        return pedido


def ja_sairam(mensagem: str) -> int:
    """Robux que já saíram, lidos do erro da fila ("Já saíram 10 Robux. Faltam 427.")."""
    import re

    achado = re.search(r"J[aá] sa[ií]ram (\d[\d.]*) Robux", mensagem or "")
    return int(achado.group(1).replace(".", "")) if achado else 0


_PAROU_NO_MEIO = "O bot parou no meio deste envio."


def _saiu_no_registro(pedido: Pedido, item: Item) -> int:
    """Robux que o registro de envios mostra para este nick nas 2 h depois do pagamento."""
    if not pedido.pago_em:
        return 0
    total = 0
    try:
        linhas = ENVIOS.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0
    for linha in linhas:
        try:
            envio = json.loads(linha)
            quando = datetime.fromisoformat(envio["quando"]).timestamp()
            if (
                envio.get("enviado")
                and str(envio["nick"]).casefold() == item.usuario.casefold()
                and pedido.pago_em <= quando <= pedido.pago_em + 2 * 3600
            ):
                total += int(envio["quantidade"])
        except (ValueError, KeyError, TypeError):
            continue
    return min(item.quantidade, total)


def _completar_parciais_antigos() -> None:
    """Pedidos que pararam no meio antes de cada parte ser gravada na hora: lê do registro."""
    mudou = False
    for p in _carregar().values():
        if p.estado != "problema":
            continue
        for item in p.itens:
            if item.estado == "falhou" and not item.enviado and item.mensagem.startswith(_PAROU_NO_MEIO):
                item.enviado = _saiu_no_registro(p, item)
                mudou = mudou or bool(item.enviado)
    if mudou:
        _salvar()


def recuperar_apos_reinicio() -> list[Pedido]:
    """Ao ligar o bot: item que só estava na fila volta para "pendente" (nunca começou).
    Item que estava "enviando" continua a mesma entrega no site, sem criar outra. Se não há
    registro dela (versão antiga), pode ter saído: NÃO reenvia, marca para conferir à mão."""
    afetados = []
    with _trava:
        _completar_parciais_antigos()
        for p in _carregar().values():
            if p.estado != "pago":
                continue
            mudou = False
            for indice, item in enumerate(p.itens):
                retoma = item.estado == "enviando" and entrega_api.em_andamento(codigo_da_entrega(p.id, indice))
                if item.estado == "na_fila" or retoma:
                    item.estado, mudou = "pendente", True
                elif item.estado == "enviando":
                    item.estado = "falhou"
                    item.mensagem = (
                        f"{_PAROU_NO_MEIO} Confira o histórico da Roblox "
                        "antes de enviar de novo."
                    )
                    mudou = True
            if mudou:
                if all(i.estado in ("entregue", "falhou") for i in p.itens):
                    p.estado = "problema"
                    p.observacao = "O bot parou durante a entrega. Confira e entregue à mão."
                afetados.append(p)
        if afetados:
            _salvar()
    return afetados
