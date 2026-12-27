"""Preço dos Robux: K = reais por 1000 Robux, que muda com a quantidade.

Dois modos (dados/precos.json):
- "faixas": três quantidades escolhidas pelo dono e o K de cada uma.
  Até a primeira, vale o primeiro K. Da última para cima, vale o último.
  Entre uma e outra, o K vai de um preço até o outro, na proporção da quantidade.
- "fixo": o mesmo K para qualquer quantidade.

    reais = robux * K / 1000   (arredondado para o centavo, meio para cima)
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

ARQUIVO = Path(__file__).resolve().parent / "dados" / "precos.json"
CENTAVO = Decimal("0.01")


@dataclass
class TabelaPrecos:
    modo: str = "faixas"  # "faixas" ou "fixo"
    k_fixo: float = 45.0
    k100: float = 47.0
    k500: float = 45.0
    k1000: float = 44.0
    faixa1: int = 100  # até esta quantidade vale k100
    faixa2: int = 500  # neste ponto vale k500
    faixa3: int = 1000  # desta quantidade para cima vale k1000
    minimo_robux: int = 10  # a Roblox não envia menos que isso
    minimo_reais: float = 0.50  # a PushinPay não cobra menos que isso
    taxa_pix_modo: str = "fixo"  # "percentual", "fixo" ou "misto"
    taxa_pix: float = 0.45  # valor fixo, em reais, somado ao que o cliente paga
    taxa_pix_pct: float = 0.0  # porcentagem do valor dos Robux
    k_anuncio: float = 45.0  # K mostrado no menu (o carrinho mostra o K real antes de pagar)

    def validar(self) -> None:
        if self.modo not in ("faixas", "fixo"):
            raise ValueError("O modo tem que ser 'faixas' ou 'fixo'.")
        for nome in ("k_fixo", "k100", "k500", "k1000"):
            valor = getattr(self, nome)
            if not (0 < float(valor) <= 1000):
                raise ValueError(f"{nome} tem que ficar entre 0 e 1000 reais por 1000 Robux.")
        if self.minimo_robux < 10:
            raise ValueError("O mínimo de Robux não pode ser menor que 10 (regra da Roblox).")
        if self.taxa_pix_modo not in ("percentual", "fixo", "misto"):
            raise ValueError("A taxa do PIX tem que ser %, fixo ou misto.")
        if not (0 <= float(self.taxa_pix) <= 50):
            raise ValueError("A taxa fixa do PIX tem que ficar entre R$ 0 e R$ 50.")
        if not (0 <= float(self.taxa_pix_pct) <= 100):
            raise ValueError("A taxa em % tem que ficar entre 0 e 100.")
        if not (0 < float(self.k_anuncio) <= 1000):
            raise ValueError("O K do anúncio tem que ficar entre 0 e 1000.")
        if self.minimo_reais < 0.5:
            raise ValueError("O mínimo em reais não pode ser menor que R$ 0,50 (regra da PushinPay).")
        a, b, c = int(self.faixa1), int(self.faixa2), int(self.faixa3)
        if not (10 <= a < b < c <= 1_000_000):
            raise ValueError(
                "As 3 quantidades precisam ir da menor para a maior, "
                "a partir de 10 Robux. Exemplo: 100, depois 400, depois 1.000."
            )


def carregar() -> TabelaPrecos:
    try:
        dados = json.loads(ARQUIVO.read_text(encoding="utf-8"))
        tabela = TabelaPrecos(**{k: v for k, v in dados.items() if k in TabelaPrecos.__annotations__})
        tabela.validar()
        return tabela
    except (OSError, ValueError, TypeError):
        return TabelaPrecos()


def salvar(tabela: TabelaPrecos) -> TabelaPrecos:
    tabela.validar()
    ARQUIVO.parent.mkdir(exist_ok=True)
    ARQUIVO.write_text(json.dumps(asdict(tabela), indent=2), encoding="utf-8")
    return tabela


def atualizar(**mudancas) -> TabelaPrecos:
    """Muda só o que vier. `preco=45` liga o modo fixo com K 45 (como o botão Valores do K do /painel)."""
    tabela = carregar()
    if mudancas.get("preco") is not None:
        tabela.modo = "fixo"
        tabela.k_fixo = float(mudancas["preco"])
    for nome in ("k100", "k500", "k1000"):
        if mudancas.get(nome) is not None:
            setattr(tabela, nome, float(mudancas[nome]))
            tabela.modo = "faixas"
    for nome in ("faixa1", "faixa2", "faixa3"):
        if mudancas.get(nome) is not None:
            setattr(tabela, nome, int(mudancas[nome]))
            tabela.modo = "faixas"
    if mudancas.get("modo"):
        tabela.modo = str(mudancas["modo"])
    if mudancas.get("taxa_pix_modo"):
        tabela.taxa_pix_modo = str(mudancas["taxa_pix_modo"])
    for nome in ("k_fixo", "minimo_robux", "minimo_reais", "taxa_pix", "taxa_pix_pct", "k_anuncio"):
        if mudancas.get(nome) is not None:
            setattr(tabela, nome, type(getattr(tabela, nome))(mudancas[nome]))
    return salvar(tabela)


def taxa_centavos(subtotal_centavos: int, tabela: TabelaPrecos | None = None) -> int:
    """Taxa do PIX deste pedido, em centavos. % incide sobre o valor dos Robux."""
    t = tabela or carregar()
    subtotal = Decimal(int(subtotal_centavos)) / 100
    taxa = Decimal(0)
    if t.taxa_pix_modo in ("percentual", "misto"):
        taxa += subtotal * Decimal(str(t.taxa_pix_pct)) / 100
    if t.taxa_pix_modo in ("fixo", "misto"):
        taxa += Decimal(str(t.taxa_pix))
    return centavos(taxa)


def _percentual(valor: Decimal | float) -> str:
    texto = k_texto(valor)
    if "," in texto:
        texto = texto.rstrip("0").rstrip(",")
    return f"{texto}%"


def texto_taxa(tabela: TabelaPrecos | None = None) -> str:
    """Como a taxa aparece: '2,5%', 'R$ 0,45' ou '2,5% + R$ 0,45'."""
    t = tabela or carregar()
    if t.taxa_pix_modo == "percentual":
        return _percentual(t.taxa_pix_pct)
    if t.taxa_pix_modo == "misto":
        return f"{_percentual(t.taxa_pix_pct)} + {reais(t.taxa_pix)}"
    return reais(t.taxa_pix)


def com_taxa(robux: int, tabela: TabelaPrecos | None = None) -> Decimal:
    """O que o cliente paga, em reais, já com a taxa do PIX."""
    t = tabela or carregar()
    sub = centavos(preco(robux, t))
    return (Decimal(sub + taxa_centavos(sub, t)) / 100).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def _pontos(tabela: TabelaPrecos) -> tuple[tuple[Decimal, Decimal], tuple[Decimal, Decimal], tuple[Decimal, Decimal]]:
    return (
        (Decimal(int(tabela.faixa1)), Decimal(str(tabela.k100))),
        (Decimal(int(tabela.faixa2)), Decimal(str(tabela.k500))),
        (Decimal(int(tabela.faixa3)), Decimal(str(tabela.k1000))),
    )


def k_para(robux: float, tabela: TabelaPrecos | None = None) -> Decimal:
    """Reais por 1000 Robux para essa quantidade."""
    t = tabela or carregar()
    if t.modo == "fixo":
        return Decimal(str(t.k_fixo))
    (q1, k1), (q2, k2), (q3, k3) = _pontos(t)
    r = Decimal(str(robux))
    if r <= q1:
        return k1
    if r >= q3:
        return k3
    if r <= q2:
        return k1 + (k2 - k1) * (r - q1) / (q2 - q1)
    return k2 + (k3 - k2) * (r - q2) / (q3 - q2)


def preco(robux: int, tabela: TabelaPrecos | None = None) -> Decimal:
    """Preço em reais (2 casas) de uma quantidade de Robux."""
    k = k_para(robux, tabela)
    return (Decimal(robux) * k / 1000).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def centavos(valor: Decimal) -> int:
    return int((valor * 100).to_integral_value(rounding=ROUND_HALF_UP))


def robux_por_reais(reais: float, tabela: TabelaPrecos | None = None) -> Decimal:
    """Quantos Robux um valor em reais compra (busca binária, porque K depende dos Robux)."""
    t = tabela or carregar()
    alvo = Decimal(str(reais))
    if alvo <= 0:
        return Decimal(0)
    baixo, alto = Decimal(0), Decimal(10_000_000)
    for _ in range(200):
        meio = (baixo + alto) / 2
        valor = meio * k_para(meio, t) / 1000
        if valor < alvo:
            baixo = meio
        else:
            alto = meio
        if alto - baixo < Decimal("0.001"):
            break
    return ((baixo + alto) / 2).quantize(CENTAVO, rounding=ROUND_HALF_UP)


def reais(valor: Decimal | float) -> str:
    """R$ 1.234,56"""
    texto = f"{Decimal(str(valor)).quantize(CENTAVO, rounding=ROUND_HALF_UP):,.2f}"
    return "R$ " + texto.replace(",", "X").replace(".", ",").replace("X", ".")


def k_texto(valor: Decimal | float) -> str:
    texto = f"{Decimal(str(valor)).quantize(CENTAVO, rounding=ROUND_HALF_UP):,.2f}"
    return texto.replace(",", "X").replace(".", ",").replace("X", ".")


def qtd_texto(valor: int) -> str:
    return f"{int(valor):,}".replace(",", ".")


def resumo_tabela(tabela: TabelaPrecos | None = None) -> list[tuple[str, Decimal]]:
    """Linhas para mostrar a tabela: (faixa, K)."""
    t = tabela or carregar()
    if t.modo == "fixo":
        return [("qualquer quantidade", Decimal(str(t.k_fixo)))]
    return [
        (f"até {qtd_texto(t.faixa1)} Robux", Decimal(str(t.k100))),
        (f"{qtd_texto(t.faixa2)} Robux", Decimal(str(t.k500))),
        (f"{qtd_texto(t.faixa3)} Robux ou mais", Decimal(str(t.k1000))),
    ]


def exemplos_quantidades(tabela: TabelaPrecos | None = None) -> list[int]:
    """Quantidades para a tabela de exemplo: os 3 pontos e um valor entre cada um."""
    t = tabela or carregar()
    a, b, c = int(t.faixa1), int(t.faixa2), int(t.faixa3)
    candidatos = [int(t.minimo_robux), a, (a + b) // 2, b, (b + c) // 2, c, c + max(1, c // 2)]
    vistos: list[int] = []
    for n in candidatos:
        if n >= 10 and n not in vistos:
            vistos.append(n)
    return vistos
