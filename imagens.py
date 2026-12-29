"""Imagens do bot no estilo do Bot MM: fundo roxo escuro com grade e pontos brilhantes,
ícones de traço com degradê roxo e brilho, títulos em Oswald e textos em Inter.

Tudo é desenhado no dobro do tamanho e reduzido no final (bordas lisas).
"""

from __future__ import annotations

import colorsys
import math
import random
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Callable

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

FONTES = Path(__file__).resolve().parent / "fontes"
SS = 2  # supersampling

# Paleta do Bot MM
FUNDO_A = (11, 7, 18)
FUNDO_B = (21, 10, 36)
ROXO = (168, 85, 247)
ROXO_CLARO = (192, 132, 252)
ROSA = (240, 171, 252)
VIOLETA = (124, 58, 237)
PAINEL = (22, 18, 30)
TEXTO = (245, 243, 255)
MUDO = (167, 160, 190)
VERDE = (74, 222, 128)
VERDE_ESCURO = (22, 163, 74)
VERMELHO = (248, 113, 113)
VERMELHO_ESCURO = (220, 38, 38)
AMARELO = (251, 191, 36)

DEGRADE_ICONE = ((0.0, ROSA), (0.45, ROXO_CLARO), (1.0, VIOLETA))
DEGRADE_TITULO = ((0.0, ROSA), (1.0, ROXO))
_TOM_PADRAO = 0x8B5CF6  # Principal do /painel: com ela, as imagens ficam neste roxo


def _hls(cor: tuple) -> tuple[float, float, float]:
    r, g, b = (c / 255 for c in cor[:3])
    h, l, s = colorsys.rgb_to_hls(r, g, b)
    return h, l, s


def _de_hls(h: float, l: float, s: float) -> tuple[int, int, int]:
    r, g, b = colorsys.hls_to_rgb(h % 1, max(0.0, min(1.0, l)), max(0.0, min(1.0, s)))
    return tuple(int(round(c * 255)) for c in (r, g, b))


@dataclass(frozen=True)
class _Paleta:
    tom: int
    fundo_a: tuple
    fundo_b: tuple
    roxo: tuple
    roxo_claro: tuple
    rosa: tuple
    violeta: tuple
    painel: tuple
    texto: tuple
    mudo: tuple
    brilho: tuple
    ceu: tuple
    degrade_icone: tuple
    degrade_titulo: tuple
    degrade_loja: tuple
    degrade_selo_loja: tuple
    degrade_titulo_loja: tuple
    magenta: tuple
    foto_fundo: tuple
    foto_a: tuple
    foto_b: tuple
    caixa_preco: tuple
    texto_qr: tuple
    passo_apagado: tuple
    texto_apagado: tuple
    anel_fila: tuple


def _paleta_roxa() -> _Paleta:
    brilho = (167, 139, 250)
    return _Paleta(
        _TOM_PADRAO, FUNDO_A, FUNDO_B, ROXO, ROXO_CLARO, ROSA, VIOLETA, PAINEL, TEXTO, MUDO, brilho, CEU,
        DEGRADE_ICONE, DEGRADE_TITULO, DEGRADE_LOJA, DEGRADE_SELO_LOJA,
        ((0, CEU), (0.55, brilho), (1, PINK)),
        (192, 38, 211), (35, 24, 51), (46, 26, 74), (26, 16, 44), (32, 26, 46), (40, 30, 60),
        (70, 60, 92), (110, 100, 135), (148, 138, 190),
    )


def _tinta(cor: tuple, h: float, s_alvo: float) -> tuple[int, int, int]:
    """Mesma claridade do roxo original, no matiz da cor Principal."""
    _h, l, s = _hls(cor)
    if l > 0.9:
        s = min(s, 0.08)
    elif s < 0.18:
        s = min(0.48, max(s, s_alvo * (0.55 if l < 0.22 else 0.22)))
    else:
        s = min(1.0, s * 0.55 + s_alvo * 0.45)
    return _de_hls(h, l, s)


@lru_cache(maxsize=8)
def _paleta_de(tom: int) -> _Paleta:
    """Principal padrão = o roxo desenhado hoje. Outra cor repinta o mesmo estilo."""
    if tom == _TOM_PADRAO:
        return _paleta_roxa()
    alvo = ((tom >> 16) & 255, (tom >> 8) & 255, tom & 255)
    h, l, s = _hls(alvo)
    if s < 0.08:
        acento = _de_hls(0, min(0.72, max(0.45, l if l > 0.2 else 0.55)), 0)

        def tinta(cor: tuple) -> tuple[int, int, int]:
            return _de_hls(0, _hls(cor)[1], 0)
    else:
        acento = alvo if 0.38 <= l <= 0.85 else _de_hls(h, 0.52 if l < 0.38 else 0.62, max(s, 0.45))

        def tinta(cor: tuple) -> tuple[int, int, int]:
            return _tinta(cor, h, s)

    rosa, claro, violeta = tinta(ROSA), tinta(ROXO_CLARO), tinta(VIOLETA)
    degrade_icone = ((0.0, rosa), (0.45, acento), (1.0, violeta))
    return _Paleta(
        tom, tinta(FUNDO_A), tinta(FUNDO_B), acento, claro, rosa, violeta, tinta(PAINEL),
        tinta(TEXTO), tinta(MUDO), acento, claro,
        degrade_icone, ((0.0, rosa), (1.0, acento)), degrade_icone,
        ((0, violeta), (0.55, acento), (1, rosa)),
        ((0, rosa), (0.55, claro), (1, acento)),
        tinta((192, 38, 211)), tinta((35, 24, 51)), tinta((46, 26, 74)), tinta((26, 16, 44)),
        tinta((32, 26, 46)), tinta((40, 30, 60)), tinta((70, 60, 92)), tinta((110, 100, 135)),
        tinta((148, 138, 190)),
    )


def _paleta() -> _Paleta:
    try:
        import personalizar

        return _paleta_de(int(personalizar.cor("principal")))
    except Exception:
        return _paleta_de(_TOM_PADRAO)


# ---------------------------------------------------------------- fontes e texto


@lru_cache(maxsize=64)
def fonte(familia: str, peso: int, tamanho: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTES / f"{familia}-latin-{peso}-normal.woff"), tamanho * SS)


def _largura(texto: str, f: ImageFont.FreeTypeFont, espaco: int = 0) -> float:
    if not espaco:
        return f.getlength(texto)
    return sum(f.getlength(c) for c in texto) + espaco * SS * max(0, len(texto) - 1)


def escrever(
    img: Image.Image,
    xy: tuple[float, float],
    texto: str,
    f: ImageFont.FreeTypeFont,
    cor=TEXTO,
    *,
    ancora: str = "ls",
    espaco: int = 0,
    degrade=None,
    brilho: tuple | None = None,
) -> float:
    """Escreve texto (coordenadas em px finais). Devolve a largura em px finais."""
    x, y = xy[0] * SS, xy[1] * SS
    largura = _largura(texto, f, espaco)
    if ancora[0] == "m":
        x -= largura / 2
    elif ancora[0] == "r":
        x -= largura
    ancora_y = "l" + ancora[1]
    mascara = Image.new("L", img.size, 0)
    d = ImageDraw.Draw(mascara)
    if espaco:
        cx = x
        for c in texto:
            d.text((cx, y), c, font=f, fill=255, anchor=ancora_y)
            cx += f.getlength(c) + espaco * SS
    else:
        d.text((x, y), texto, font=f, fill=255, anchor=ancora_y)
    if brilho:
        halo, origem = _desfocar(mascara, 10 * SS)
        if halo is not None:
            img.paste(
                Image.new("RGBA", halo.size, (*brilho[:3], 255)),
                origem,
                halo.point(lambda v: int(v * brilho[3])),
            )
    if degrade:
        caixa = mascara.getbbox() or (0, 0, 1, 1)
        camada = _degrade_linear(img.size, degrade, caixa, horizontal=True)
        img.paste(camada, (caixa[0], caixa[1]), mascara.crop(caixa))
    else:
        caixa = mascara.getbbox()
        if caixa:
            recorte = mascara.crop(caixa)
            if len(cor) == 4:
                recorte = recorte.point(lambda v: v * cor[3] // 255)
            img.paste(Image.new("RGBA", recorte.size, (*cor[:3], 255)), caixa[:2], recorte)
    return largura / SS


def caber(texto: str, familia: str, peso: int, tamanho: int, maximo: float, minimo: int = 14):
    """Diminui a fonte até o texto caber em `maximo` px finais."""
    while tamanho > minimo and fonte(familia, peso, tamanho).getlength(texto) / SS > maximo:
        tamanho -= 2
    f = fonte(familia, peso, tamanho)
    if f.getlength(texto) / SS > maximo:
        while texto and f.getlength(texto + "…") / SS > maximo:
            texto = texto[:-1]
        texto += "…"
    return texto, f


# ---------------------------------------------------------------- formas e cores


_TONS = 4096  # passos do degradê: mais que os 256 de cada cor, para não aparecer faixa


def _degrade_linear(tamanho, paradas, caixa=None, horizontal=False, diagonal=False) -> Image.Image:
    """Degradê. Com caixa, devolve só esse retângulo (o resto era mascarado)."""
    largura, altura = tamanho
    if caixa is None:
        x0, y0, x1, y1 = 0, 0, largura, altura
    else:
        x0, y0, x1, y1 = (int(v) for v in caixa)
        x0, y0 = max(0, x0), max(0, y0)
        x1 = min(largura, max(x0 + 1, x1))
        y1 = min(altura, max(y0 + 1, y1))
    w, h = x1 - x0, y1 - y0
    # Uma tira com todas as cores do degradê, esticada na direção pedida. Só com o Pillow:
    # o numpy fazia o Discloud instalar um pacote que não existe mais e o build falhava.
    tira = Image.new("RGBA", (_TONS, 1), (0, 0, 0, 255))
    pontos = tira.load()
    for i in range(_TONS):
        t = i / (_TONS - 1)
        for (p0, c0), (p1, c1) in zip(paradas, paradas[1:]):
            if p0 <= t <= p1:
                k = (t - p0) / max(1e-6, p1 - p0)
                pontos[i, 0] = (*(int(a * (1 - k) + b * k) for a, b in zip(c0, c1)), 255)
    if diagonal:
        dx, dy = _TONS / (2 * w), _TONS / (2 * h)
    elif horizontal:
        dx, dy = _TONS / w, 0.0
    else:
        dx, dy = 0.0, _TONS / h
    return tira.transform((w, h), Image.Transform.AFFINE, (dx, dy, 0, 0, 0, 0.5), Image.Resampling.NEAREST)


def _s(v: float) -> int:
    return int(round(v * SS))


def _desfocar(mascara: Image.Image, raio: float) -> tuple[Image.Image | None, tuple[int, int]]:
    """Desfoque só em volta do desenho. O miolo fica igual ao desfoque da imagem inteira."""
    caixa = mascara.getbbox()
    if not caixa or raio <= 0:
        return None, (0, 0)
    pad = int(raio * 3) + 2
    x0 = max(0, caixa[0] - pad)
    y0 = max(0, caixa[1] - pad)
    x1 = min(mascara.size[0], caixa[2] + pad)
    y1 = min(mascara.size[1], caixa[3] + pad)
    return mascara.crop((x0, y0, x1, y1)).filter(ImageFilter.GaussianBlur(raio)), (x0, y0)


def retangulo(img, caixa, raio, *, fundo=None, borda=None, largura=2, sombra=None, degrade=None):
    """Retângulo arredondado em px finais. sombra=(r,g,b,alfa,desfoque)."""
    x0, y0, x1, y1 = (_s(v) for v in caixa)
    if sombra:
        mascara = Image.new("L", img.size, 0)
        ImageDraw.Draw(mascara).rounded_rectangle((x0, y0, x1, y1), _s(raio), fill=255)
        halo, origem = _desfocar(mascara, _s(sombra[4]))
        if halo is not None:
            img.paste(
                Image.new("RGBA", halo.size, (*sombra[:3], 255)),
                origem,
                halo.point(lambda v: int(v * sombra[3])),
            )
    if degrade:
        mascara = Image.new("L", (max(1, x1 - x0), max(1, y1 - y0)), 0)
        ImageDraw.Draw(mascara).rounded_rectangle((0, 0, x1 - x0, y1 - y0), _s(raio), fill=255)
        camada = _degrade_linear((x1 - x0, y1 - y0), degrade, horizontal=True)
        img.paste(camada, (x0, y0), mascara)
    if fundo is not None:
        camada = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(camada).rounded_rectangle((x0, y0, x1, y1), _s(raio), fill=fundo)
        img.alpha_composite(camada)
    if borda is not None:
        camada = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(camada).rounded_rectangle((x0, y0, x1, y1), _s(raio), outline=borda, width=_s(largura))
        img.alpha_composite(camada)


@lru_cache(maxsize=24)
def _fundo_pronto(w: int, h: int, brilhos: tuple, semente: int, tom: int) -> Image.Image:
    pal = _paleta_de(tom)
    W, H = w * SS, h * SS
    img = _degrade_linear((W, H), ((0, pal.fundo_a), (1, pal.fundo_b)), diagonal=True)
    for fx, fy, raio in brilhos:
        # Um círculo por nível de brilho, do maior (apagado) para o menor (forte).
        alfa = Image.new("L", (W, H), 0)
        circulo = ImageDraw.Draw(alfa)
        cx, cy, teto = fx * W, fy * H, 0.35 * 255
        for nivel in range(1, int(teto) + 1):
            r = (1 - (nivel / teto) ** (1 / 1.6)) * raio * SS
            circulo.ellipse((cx - r, cy - r, cx + r, cy + r), fill=nivel)
        img.paste(Image.new("RGBA", (W, H), (*pal.roxo, 255)), (0, 0), alfa)
    grade = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    g = ImageDraw.Draw(grade)
    for x in range(0, W, 40 * SS):
        g.line((x, 0, x, H), fill=(255, 255, 255, 9), width=SS)
    for y in range(0, H, 40 * SS):
        g.line((0, y, W, y), fill=(255, 255, 255, 9), width=SS)
    img.alpha_composite(grade)
    pontos = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    p = ImageDraw.Draw(pontos)
    aleatorio = random.Random(semente)
    for _ in range(int(w * h / 9600)):
        x, y = aleatorio.random() * W, aleatorio.random() * H
        r = (0.8 + aleatorio.random() * 2) * SS
        p.ellipse((x - r, y - r, x + r, y + r), fill=(*pal.roxo_claro, int(255 * (0.2 + aleatorio.random() * 0.6))))
    img.alpha_composite(pontos.filter(ImageFilter.GaussianBlur(4 * SS)))
    img.alpha_composite(pontos)
    return img


def fundo_mm(w: int, h: int, brilhos=((0.78, 0.5, 460),), semente: int = 21) -> Image.Image:
    """Fundo do Bot MM na cor Principal. O mesmo tamanho e a mesma cor só copia da memória."""
    return _fundo_pronto(w, h, tuple(tuple(b) for b in brilhos), semente, _paleta().tom).copy()


def moldura(img: Image.Image) -> None:
    """Borda arredondada de fora, como nos banners do Bot MM."""
    w, h = img.size[0] // SS, img.size[1] // SS
    retangulo(img, (4, 4, w - 4, h - 4), 22, borda=(*_paleta().roxo, 90), largura=2)


def finalizar(img: Image.Image) -> bytes:
    pronto = img.resize((img.size[0] // SS, img.size[1] // SS), Image.LANCZOS)
    saida = BytesIO()
    pronto.save(saida, format="PNG", compress_level=1)
    return saida.getvalue()


# ---------------------------------------------------------------- ícones (grade 0..100)


class _Caneta:
    """Desenha numa máscara com traço redondo. Coordenadas na grade 0..100."""

    def __init__(self, tamanho: int, espessura: float = 9) -> None:
        self.k = tamanho / 100 * 0.9
        self.off = tamanho * 0.05
        self.mascara = Image.new("L", (tamanho, tamanho), 0)
        self.d = ImageDraw.Draw(self.mascara)
        self.w = max(1, int(espessura * self.k))

    def _p(self, x, y):
        return (self.off + x * self.k, self.off + y * self.k)

    def _ponta(self, x, y):
        r = self.w / 2
        self.d.ellipse((x - r, y - r, x + r, y + r), fill=255)

    def linha(self, *pts, fechar=False):
        pontos = [self._p(pts[i], pts[i + 1]) for i in range(0, len(pts), 2)]
        if fechar:
            pontos.append(pontos[0])
        self.d.line(pontos, fill=255, width=self.w, joint="curve")
        for x, y in pontos:
            self._ponta(x, y)

    def circulo(self, x, y, r):
        cx, cy = self._p(x, y)
        rr = r * self.k
        self.d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), outline=255, width=self.w)

    def ponto(self, x, y, r):
        cx, cy = self._p(x, y)
        rr = r * self.k
        self.d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=255)

    def arco(self, x, y, r, ini, fim, passos=48):
        pts = []
        for i in range(passos + 1):
            a = ini + (fim - ini) * i / passos
            pts += [x + r * math.cos(a), y + r * math.sin(a)]
        self.linha(*pts)

    def caixa(self, x, y, w, h, r):
        x0, y0 = self._p(x, y)
        x1, y1 = self._p(x + w, y + h)
        self.d.rounded_rectangle((x0, y0, x1, y1), r * self.k, outline=255, width=self.w)

    def curva(self, x0, y0, cx, cy, x1, y1, passos=30):
        pts = []
        for i in range(passos + 1):
            t = i / passos
            pts += [
                (1 - t) ** 2 * x0 + 2 * (1 - t) * t * cx + t * t * x1,
                (1 - t) ** 2 * y0 + 2 * (1 - t) * t * cy + t * t * y1,
            ]
        self.linha(*pts)


def _hexagono(c: _Caneta, cx, cy, r, girar=-90):
    pts = []
    for i in range(6):
        a = math.radians(girar + i * 60)
        pts += [cx + r * math.cos(a), cy + r * math.sin(a)]
    c.linha(*pts, fechar=True)


def _user(c: _Caneta, dx=0):
    c.circulo(50 + dx, 34, 14)
    c.curva(22 + dx, 84, 50 + dx, 40, 78 + dx, 84)


ICONES: dict[str, Callable[[_Caneta], None]] = {
    "robux": lambda c: (_hexagono(c, 50, 50, 38, girar=-90), c.caixa(38, 38, 24, 24, 3)),
    "enviar": lambda c: (c.linha(50, 64, 50, 14), c.linha(32, 32, 50, 14, 68, 32), c.linha(16, 60, 16, 84, 84, 84, 84, 60)),
    "pessoa": lambda c: _user(c),
    "ok": lambda c: c.linha(22, 52, 42, 72, 78, 30),
    "nao": lambda c: (c.linha(28, 28, 72, 72), c.linha(72, 28, 28, 72)),
    "espera": lambda c: (c.circulo(50, 50, 36), c.linha(50, 28, 50, 50, 66, 60)),
    "fila": lambda c: (
        c.ponto(20, 30, 5), c.ponto(20, 50, 5), c.ponto(20, 70, 5),
        c.linha(36, 30, 84, 30), c.linha(36, 50, 84, 50), c.linha(36, 70, 84, 70),
    ),
    "cadeado": lambda c: (c.caixa(20, 44, 60, 44, 8), c.linha(32, 44, 32, 32), c.arco(50, 32, 18, math.pi, 2 * math.pi), c.linha(68, 32, 68, 44), c.ponto(50, 64, 5)),
    "carteira": lambda c: (c.caixa(12, 26, 76, 58, 10), c.linha(18, 26, 64, 12, 70, 26), c.caixa(58, 46, 30, 18, 5), c.ponto(68, 55, 3.5)),
    "escudo": lambda c: (c.linha(50, 10, 84, 22, 84, 48, 50, 90, 16, 48, 16, 22, fechar=True), c.linha(34, 50, 46, 62, 68, 38)),
    "brilho": lambda c: (_estrela(c, 42, 58, 32), _estrela(c, 78, 22, 14)),
    "recibo": lambda c: (c.linha(22, 10, 60, 10, 80, 30, 80, 90, 22, 90, fechar=True), c.linha(60, 10, 60, 30, 80, 30), c.linha(34, 50, 68, 50), c.linha(34, 66, 68, 66)),
    "raio": lambda c: c.linha(56, 8, 22, 56, 50, 56, 42, 92, 78, 42, 50, 42, 56, 8, fechar=True),
    "celular": lambda c: (c.caixa(30, 10, 40, 80, 9), c.linha(44, 76, 56, 76)),
    "busca": lambda c: (c.circulo(44, 44, 22), c.linha(60, 60, 82, 82)),
}


def _estrela(c: _Caneta, x, y, r):
    pts = []
    for (ax, ay), (bx, by) in zip([(x, y - r), (x + r, y), (x, y + r), (x - r, y)], [(x + r, y), (x, y + r), (x - r, y), (x, y - r)]):
        for i in range(17):
            t = i / 16
            pts += [(1 - t) ** 2 * ax + 2 * (1 - t) * t * x + t * t * bx, (1 - t) ** 2 * ay + 2 * (1 - t) * t * y + t * t * by]
    c.linha(*pts)


def icone(nome: str, tamanho: int, paradas=DEGRADE_ICONE, brilho=(*ROXO, 0.65)) -> Image.Image:
    """Ícone RGBA com degradê e brilho (igual ao renderIcon do Bot MM)."""
    escala = 4
    caneta = _Caneta(tamanho * escala)
    ICONES[nome](caneta)
    mascara = caneta.mascara.resize((tamanho, tamanho), Image.LANCZOS)
    saida = Image.new("RGBA", (tamanho, tamanho), (0, 0, 0, 0))
    if brilho:
        halo = mascara.filter(ImageFilter.GaussianBlur(max(1, tamanho * 0.05)))
        saida.paste(Image.new("RGBA", saida.size, (*brilho[:3], 255)), (0, 0), halo.point(lambda v: int(v * brilho[3])))
    saida.paste(_degrade_linear(saida.size, paradas, diagonal=True), (0, 0), mascara)
    return saida


def emoji_png(nome: str, paradas=DEGRADE_ICONE, brilho=(*ROXO, 0.65)) -> bytes:
    """PNG 128x128 para emoji do aplicativo no Discord."""
    saida = BytesIO()
    icone(nome, 128, paradas, brilho).save(saida, format="PNG")
    return saida.getvalue()


# ---------------------------------------------------------------- ícones da loja
# Desenho e degradê próprios (azul-céu -> violeta -> rosa), diferentes dos do envio.

CEU = (125, 211, 252)
PINK = (244, 114, 182)
DEGRADE_LOJA = ((0.0, CEU), (0.5, (167, 139, 250)), (1.0, PINK))
BRILHO_LOJA = ((167, 139, 250), 0.7)


def _carrinho(c: _Caneta):
    c.linha(8, 18, 22, 18, 32, 66, 80, 66, 90, 32, 26, 32)
    c.ponto(38, 82, 7)
    c.ponto(74, 82, 7)


def _pix(c: _Caneta):
    c.linha(50, 8, 92, 50, 50, 92, 8, 50, fechar=True)
    c.linha(30, 50, 42, 38, 58, 62, 70, 50)


def _mais(c: _Caneta):
    c.circulo(50, 50, 38)
    c.linha(50, 32, 50, 68)
    c.linha(32, 50, 68, 50)


def _menos(c: _Caneta):
    c.circulo(50, 50, 38)
    c.linha(32, 50, 68, 50)


def _lixo(c: _Caneta):
    c.linha(16, 26, 84, 26)
    c.linha(38, 26, 40, 14, 60, 14, 62, 26)
    c.linha(24, 26, 30, 88, 70, 88, 76, 26)
    c.linha(43, 42, 43, 72)
    c.linha(57, 42, 57, 72)


def _sacola(c: _Caneta):
    c.linha(18, 34, 82, 34, 88, 88, 12, 88, fechar=True)
    c.arco(50, 34, 16, 3.1416, 2 * 3.1416)


def _calc(c: _Caneta):
    c.caixa(20, 10, 60, 80, 10)
    c.caixa(32, 22, 36, 16, 3)
    for y in (54, 72):
        for x in (36, 50, 64):
            c.ponto(x, y, 4.5)


def _presente(c: _Caneta):
    c.caixa(14, 40, 72, 20, 4)
    c.linha(20, 60, 20, 88, 80, 88, 80, 60)
    c.linha(50, 40, 50, 88)
    c.curva(50, 40, 30, 14, 34, 40)
    c.curva(50, 40, 70, 14, 66, 40)


def _dinheiro(c: _Caneta):
    c.circulo(50, 50, 38)
    c.linha(62, 34, 44, 34, 38, 40, 40, 48, 60, 52, 62, 60, 56, 66, 38, 66)
    c.linha(50, 24, 50, 34)
    c.linha(50, 66, 50, 76)


def _caixa(c: _Caneta):
    c.linha(50, 12, 86, 30, 86, 70, 50, 88, 14, 70, 14, 30, fechar=True)
    c.linha(14, 30, 50, 48, 86, 30)
    c.linha(50, 48, 50, 88)
    c.linha(32, 21, 68, 39)


def _relogio(c: _Caneta):
    c.circulo(50, 54, 34)
    c.linha(50, 36, 50, 54, 62, 62)
    c.linha(40, 10, 60, 10)


def _estrela5(c: _Caneta):
    """Estrela de 5 pontas, só o contorno (o degradê do tema pinta o traço)."""
    pts = []
    for i in range(10):
        r = 42 if i % 2 == 0 else 18
        a = math.radians(-90 + i * 36)
        pts += [50 + r * math.cos(a), 54 + r * math.sin(a)]
    c.linha(*pts, fechar=True)


def _selo_ok(c: _Caneta):
    pts = []
    import math as _m

    for i in range(16):
        r = 40 if i % 2 == 0 else 33
        a = _m.radians(i * 22.5)
        pts += [50 + r * _m.cos(a), 50 + r * _m.sin(a)]
    c.linha(*pts, fechar=True)
    c.linha(36, 51, 46, 61, 65, 41)


ICONES.update(
    {
        "carrinho": _carrinho,
        "pix": _pix,
        "mais": _mais,
        "menos": _menos,
        "lixo": _lixo,
        "sacola": _sacola,
        "calculadora": _calc,
        "presente": _presente,
        "dinheiro": _dinheiro,
        "caixa": _caixa,
        "relogio": _relogio,
        "selo_ok": _selo_ok,
        "estrela": _estrela5,
    }
)


def _ic_loja(img, nome, x, y, tamanho):
    pal = _paleta()
    colar_icone(img, nome, x, y, tamanho, pal.degrade_loja, (*pal.brilho, 0.7))


def _caixa_loja(img, nome, x, y, tamanho=44):
    pal = _paleta()
    retangulo(img, (x, y, x + tamanho, y + tamanho), 12, fundo=(*pal.painel, 235),
              borda=(*pal.brilho, 110), largura=1.5)
    _ic_loja(img, nome, x + tamanho * 0.2, y + tamanho * 0.2, tamanho * 0.6)


DEGRADE_SELO_LOJA = ((0, (14, 165, 233)), (0.5, (139, 92, 246)), (1, (219, 39, 119)))


def _quadradinho_foto(img, url, x, y, tamanho):
    """Avatar pequeno sem anel (linhas do carrinho)."""
    retangulo(img, (x, y, x + tamanho, y + tamanho), tamanho * 0.28, fundo=(*_paleta().foto_fundo, 255))
    dados = _baixar(url) if url else None
    if dados:
        foto = Image.open(BytesIO(dados)).convert("RGBA").resize((_s(tamanho), _s(tamanho)), Image.LANCZOS)
        mascara = Image.new("L", foto.size, 0)
        ImageDraw.Draw(mascara).rounded_rectangle((0, 0, foto.size[0] - 1, foto.size[1] - 1), _s(tamanho * 0.28), fill=255)
        img.paste(foto, (_s(x), _s(y)), mascara)
    else:
        _ic_loja(img, "pessoa" if "pessoa" in ICONES else "sacola", x + tamanho * 0.2, y + tamanho * 0.2, tamanho * 0.6)


def banner_loja(k_anuncio: str, taxa: str, minimo_robux: int = 10) -> bytes:
    """Banner do menu da loja: "Compre Robux Via Plus" e o preço por 1.000."""
    W, H = 1200, 520
    img = fundo_mm(W, H, brilhos=((0.8, 0.45, 520), (0.0, 1.0, 380)), semente=33)
    moldura(img)
    pal = _paleta()
    degrade_titulo = pal.degrade_titulo_loja
    _ic_loja(img, "sacola", 58, 50, 34)
    escrever(img, (106, 78), "SMOKING SENDER", fonte("oswald", 600, 22), pal.ceu, espaco=7)
    escrever(img, (54, 178), "Compre Robux", fonte("inter", 800, 76), TEXTO, brilho=(255, 255, 255, 0.12))
    escrever(img, (54, 268), "Via Plus", fonte("inter", 800, 76), degrade=degrade_titulo, brilho=(*pal.brilho, 0.35))
    escrever(img, (58, 318), "Pague no PIX e receba direto no seu @username.", fonte("inter", 500, 23), MUDO)
    itens = (
        ("pix", "PIX na hora", "QR Code e copia e cola"),
        ("presente", "Entrega automática", "enviado assim que o PIX cai"),
        ("carrinho", "Várias contas", "monte o carrinho com quem quiser"),
    )
    for i, (ic, titulo, sub) in enumerate(itens):
        y = 356 + i * 50
        _caixa_loja(img, ic, 56, y, 40)
        escrever(img, (110, y + 18), titulo, fonte("inter", 700, 20), TEXTO)
        escrever(img, (110, y + 38), sub, fonte("inter", 500, 15), MUDO)

    px0, py0, px1, py1 = 680, 70, 1150, 390
    retangulo(img, (px0, py0, px1, py1), 24, fundo=(*pal.painel, 242), borda=(*pal.brilho, 150), largura=2,
              sombra=(*pal.brilho, 0.35, 40))
    _ic_loja(img, "dinheiro", px0 + 30, py0 + 28, 30)
    escrever(img, (px0 + 74, py0 + 54), "PREÇO", fonte("oswald", 600, 26), TEXTO, espaco=4)
    selo(img, f"MÍN. {minimo_robux}", px1 - 30, py0 + 46, paradas=pal.degrade_selo_loja, tamanho=16, ancora="r")
    retangulo(img, (px0 + 22, py0 + 86, px1 - 22, py0 + 236), 20, fundo=(*pal.caixa_preco, 255),
              borda=(*pal.brilho, 70))
    escrever(img, (px0 + 48, py0 + 120), "R$", fonte("oswald", 600, 30), (*pal.brilho,))
    k_txt, f_k = caber(k_anuncio, "oswald", 700, 88, 210)
    largura = escrever(img, (px0 + 88, py0 + 194), k_txt, f_k, TEXTO, brilho=(*pal.brilho, 0.4))
    escrever(img, (px0 + 100 + largura, py0 + 160), "por", fonte("inter", 500, 18), MUDO)
    escrever(img, (px0 + 100 + largura, py0 + 188), "1.000 Robux", fonte("inter", 700, 20), TEXTO)
    _ic_loja(img, "pix", px0 + 30, py0 + 256, 24)
    linha_taxa, fonte_taxa = caber(
        f"+ {taxa} de taxa do PIX por pedido", "inter", 500, 18, px1 - (px0 + 66) - 36,
    )
    escrever(img, (px0 + 66, py0 + 276), linha_taxa, fonte_taxa, MUDO)
    return finalizar(img)


def cartao_carrinho(
    itens: list[tuple[str, str, str, int]],
    total: int,
    k: str,
    valor: str,
    *,
    estoque: int,
    ilimitado: bool = False,
    aviso: str = "",
    estado: str = "",
    taxa: str = "",
) -> bytes:
    """Carrinho: uma linha por conta (foto, nome, @, Robux) e o total com o preço."""
    linhas = max(1, len(itens))
    W, H = 1000, 96 + linhas * 78 + 10 + 96 + 34 + (30 if aviso else 0) + (26 if taxa else 0)
    img = fundo_mm(W, H, brilhos=((0.85, 0.15, 380), (0.1, 0.9, 340)), semente=11)
    moldura(img)
    pal = _paleta()
    _ic_loja(img, "carrinho", 40, 30, 30)
    escrever(img, (82, 56), "CARRINHO", fonte("oswald", 600, 26), TEXTO, espaco=5)
    escrever(img, (262, 55), f"{len(itens)} conta(s)", fonte("inter", 500, 18), MUDO)
    if estado:
        cores = {
            "PAGO": ((0, VERDE_ESCURO), (1, (34, 197, 94))),
            "ENTREGUE": ((0, VERDE_ESCURO), (1, (34, 197, 94))),
            "ENTREGANDO": pal.degrade_selo_loja,
            "AGUARDANDO PIX": pal.degrade_selo_loja,
            "EXPIRADO": ((0, (82, 82, 110)), (1, (63, 63, 90))),
            "CANCELADO": ((0, (82, 82, 110)), (1, (63, 63, 90))),
            "PROBLEMA": ((0, VERMELHO_ESCURO), (1, (239, 68, 68))),
        }
        selo(img, estado, W - 40, 44, paradas=cores.get(estado, pal.degrade_selo_loja), tamanho=16, ancora="r")
    else:
        selo(img, "ESTOQUE ILIMITADO" if ilimitado else f"ESTOQUE {quantia(estoque)}", W - 40, 44, paradas=pal.degrade_selo_loja, tamanho=16, ancora="r")
    y = 96
    if not itens:
        retangulo(img, (40, y, W - 40, y + 66), 16, fundo=(*pal.painel, 230), borda=(*pal.brilho, 60))
        escrever(img, (W / 2, y + 41), "Adicione uma conta do Roblox para começar", fonte("inter", 600, 20), MUDO, ancora="ms")
        y += 78
    for i, (exibicao, usuario, foto, qtd) in enumerate(itens):
        retangulo(img, (40, y, W - 40, y + 66), 16, fundo=(*pal.painel, 235), borda=(*pal.brilho, 70))
        escrever(img, (62, y + 41), f"{i + 1}", fonte("oswald", 600, 20), (*pal.brilho,))
        _quadradinho_foto(img, foto, 90, y + 9, 48)
        nome, f_nome = caber(exibicao or usuario, "inter", 700, 20, 360)
        escrever(img, (154, y + 30), nome, f_nome, TEXTO)
        escrever(img, (154, y + 53), f"@{usuario}", fonte("inter", 500, 15), MUDO)
        _ic_loja(img, "robux" if "robux" in ICONES else "caixa", W - 250, y + 17, 32)
        escrever(img, (W - 60, y + 44), quantia(qtd), fonte("oswald", 700, 30), TEXTO, ancora="rs")
        y += 78
    # total
    y += 10
    retangulo(img, (40, y, W - 40, y + 96), 20, fundo=(*pal.painel, 245), borda=(*pal.brilho, 140),
              sombra=(*pal.brilho, 0.3, 28))
    escrever(img, (66, y + 38), "TOTAL", fonte("oswald", 600, 18), MUDO, espaco=4)
    escrever(img, (66, y + 76), f"{quantia(total)} Robux", fonte("oswald", 700, 34), TEXTO)
    escrever(img, (420, y + 38), "K APLICADO", fonte("oswald", 600, 18), MUDO, espaco=4)
    escrever(img, (420, y + 76), f"R$ {k}", fonte("oswald", 700, 30), (*pal.brilho,))
    escrever(img, (W - 66, y + 38), "VALOR", fonte("oswald", 600, 18), MUDO, espaco=4, ancora="rs")
    escrever(img, (W - 66, y + 80), valor, fonte("oswald", 700, 42), TEXTO, ancora="rs",
             brilho=(*pal.brilho, 0.35), degrade=None)
    if taxa:
        escrever(img, (W - 66, y + 120), f"inclui {taxa} de taxa do PIX", fonte("inter", 500, 15), MUDO, ancora="rs")
    if aviso:
        escrever(img, (W / 2, H - 22), aviso, fonte("inter", 600, 17), AMARELO, ancora="ms")
    return finalizar(img)


def _qr_preenchido(qr_png: bytes, lado: int) -> Image.Image | None:
    """Corta a margem branca e estica o código até ocupar a caixa, sem esmagar."""
    try:
        bruto = Image.open(BytesIO(qr_png)).convert("L")
    except Exception:
        return None
    tinta = bruto.point(lambda p: 255 if p < 180 else 0)
    caixa = tinta.getbbox()
    if caixa:
        x0, y0, x1, y1 = caixa
        folga = max(2, int(0.02 * max(x1 - x0, y1 - y0)))
        cx = (x0 + x1) / 2
        cy = (y0 + y1) / 2
        meia = max(x1 - x0, y1 - y0) / 2 + folga
        recorte = bruto.crop((
            max(0, int(cx - meia)),
            max(0, int(cy - meia)),
            min(bruto.width, int(cx + meia)),
            min(bruto.height, int(cy + meia)),
        ))
        lado_img = max(recorte.size)
        bruto = Image.new("L", (lado_img, lado_img), 255)
        bruto.paste(recorte, ((lado_img - recorte.width) // 2, (lado_img - recorte.height) // 2))
    return bruto.convert("RGBA").resize((_s(lado), _s(lado)), Image.NEAREST)


def cartao_pix(qr_png: bytes, valor: str, total: int, codigo_pedido: str, minutos: int) -> bytes:
    """PIX para pagar: QR Code em destaque, valor e passo a passo."""
    W, H = 1000, 460
    img = fundo_mm(W, H, brilhos=((0.22, 0.5, 380), (0.9, 0.1, 300)), semente=5)
    moldura(img)
    # Caixa branca de 44 a 416, canto arredondado. O código fica na área reta, sem a ponta cortada.
    pal = _paleta()
    retangulo(img, (44, 44, 416, 416), 26, fundo=(255, 255, 255, 255), sombra=(*pal.brilho, 0.5, 36))
    qr = _qr_preenchido(qr_png, 316) if qr_png else None
    if qr is not None:
        img.alpha_composite(qr, (_s(72), _s(72)))
    else:
        escrever(img, (230, 236), "Use o copia e cola", fonte("inter", 700, 22), pal.texto_qr, ancora="mm")
    # texto
    _ic_loja(img, "pix", 452, 46, 34)
    escrever(img, (498, 74), "PAGUE COM PIX", fonte("oswald", 600, 26), TEXTO, espaco=4)
    selo(img, codigo_pedido, W - 40, 62, paradas=pal.degrade_selo_loja, tamanho=16, ancora="r")
    escrever(img, (456, 132), "VALOR", fonte("oswald", 600, 17), MUDO, espaco=4)
    valor_txt, f_valor = caber(valor, "oswald", 700, 70, 480)
    escrever(img, (452, 206), valor_txt, f_valor, TEXTO, brilho=(*pal.brilho, 0.4))
    escrever(img, (456, 244), f"{quantia(total)} Robux", fonte("inter", 600, 22), (*pal.brilho,))
    passos = (
        ("pix", "Abra o app do banco e escolha PIX"),
        ("sacola", "Leia o QR Code ou use o copia e cola"),
        ("presente", "Os Robux saem sozinhos depois do pagamento"),
    )
    for i, (ic, texto) in enumerate(passos):
        y = 280 + i * 44
        _caixa_loja(img, ic, 456, y, 34)
        escrever(img, (504, y + 23), texto, fonte("inter", 500, 17), TEXTO)
    _ic_loja(img, "relogio", 456, 414, 22)
    escrever(img, (486, 432), f"Este PIX vale {minutos} minutos", fonte("inter", 500, 16), MUDO)
    return finalizar(img)


def cartao_compra(nome: str, foto: str, robux: int, valor: str) -> bytes:
    """Aviso de compra: foto do Discord de quem comprou, a quantia e o valor."""
    if "discordapp.com" not in (foto or ""):
        foto = ""
    W, H = 1100, 480
    img = fundo_mm(W, H, brilhos=((0.16, 0.42, 420), (0.86, 0.18, 360)), semente=19)
    moldura(img)
    _ic_loja(img, "sacola", 48, 34, 32)
    pal = _paleta()
    escrever(img, (92, 60), "SMOKING SENDER", fonte("oswald", 600, 22), pal.ceu, espaco=6)
    selo(img, "COMPRA", W - 44, 50, paradas=((0, VERDE_ESCURO), (1, (34, 197, 94))), tamanho=16, ancora="r")

    retangulo(img, (40, 104, 430, H - 36), 26, fundo=(*pal.painel, 242), borda=(*VERDE, 150), largura=2,
              sombra=(*VERDE, 0.22, 28))
    avatar(img, foto, 135, 132, 200, anel=VERDE)
    nome_txt, f_nome = caber(nome or "Cliente", "inter", 800, 34, 340)
    escrever(img, (235, 372), nome_txt, f_nome, TEXTO, ancora="ms")
    escrever(img, (235, 408), "CLIENTE", fonte("oswald", 600, 16), MUDO, ancora="ms", espaco=4)

    retangulo(img, (454, 104, W - 40, 292), 26, fundo=(*pal.painel, 245), borda=(*pal.brilho, 150), largura=2,
              sombra=(*pal.brilho, 0.32, 30))
    escrever(img, (490, 150), "QUANTIA", fonte("oswald", 600, 18), MUDO, espaco=4)
    _ic_loja(img, "robux", 490, 176, 72)
    qtd, f_qtd = caber(quantia(robux), "oswald", 700, 78, 430)
    escrever(img, (580, 248), qtd, f_qtd, TEXTO, brilho=(*pal.brilho, 0.4))

    retangulo(img, (454, 312, W - 40, H - 36), 26, fundo=(*pal.painel, 245), borda=(*VERDE, 140), largura=2,
              sombra=(*VERDE, 0.2, 24))
    escrever(img, (490, 352), "VALOR", fonte("oswald", 600, 18), MUDO, espaco=4)
    _ic_loja(img, "dinheiro", 490, 368, 48)
    valor_txt, f_val = caber(valor, "oswald", 700, 52, 480)
    escrever(img, (554, 416), valor_txt, f_val, TEXTO, brilho=(74, 222, 128, 0.3))
    return finalizar(img)


def colar_icone(img, nome, x, y, tamanho, paradas=None, brilho=None):
    pal = _paleta()
    if paradas is None:
        paradas = pal.degrade_icone
    if brilho is None:
        brilho = (*pal.roxo, 0.65)
    ic = icone(nome, _s(tamanho), paradas, brilho)
    img.alpha_composite(ic, (_s(x), _s(y)))


def caixa_icone(img, nome, x, y, tamanho=48, paradas=None):
    """Quadradinho escuro com borda na cor Principal e o ícone dentro."""
    pal = _paleta()
    if paradas is None:
        paradas = pal.degrade_icone
    retangulo(img, (x, y, x + tamanho, y + tamanho), 12, fundo=(*pal.painel, 235), borda=(*pal.roxo, 110), largura=1.5)
    colar_icone(img, nome, x + tamanho * 0.2, y + tamanho * 0.2, tamanho * 0.6, paradas, (*pal.roxo, 0.65))


def selo(img, texto, x, y, *, paradas=None, cor=TEXTO, tamanho=20, ancora="l") -> float:
    """Selo arredondado com degradê (a pílula "R$ 1,30" do Bot MM). y = centro."""
    if paradas is None:
        pal = _paleta()
        paradas = ((0, pal.violeta), (1, pal.magenta))
    f = fonte("oswald", 600, tamanho)
    largura = f.getlength(texto) / SS + 30
    altura = tamanho + 18
    x0 = x - largura if ancora == "r" else x - largura / 2 if ancora == "m" else x
    retangulo(img, (x0, y - altura / 2, x0 + largura, y + altura / 2), altura / 2, degrade=paradas,
              sombra=(*paradas[-1][1], 0.45, 12))
    escrever(img, (x0 + largura / 2, y), texto, f, cor, ancora="mm")
    return largura


# ---------------------------------------------------------------- avatar


@lru_cache(maxsize=128)
def _baixar(url: str) -> bytes | None:
    if not url.startswith("https://"):
        return None
    try:
        pedido = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(pedido, timeout=10) as r:
            return r.read()
    except Exception:
        return None


def avatar(img, url: str, x, y, tamanho, *, anel=None, raio=None):
    """Foto quadrada arredondada com anel e brilho na cor do estado."""
    pal = _paleta()
    if anel is None:
        anel = pal.roxo
    raio = tamanho * 0.26 if raio is None else raio
    retangulo(img, (x - 4, y - 4, x + tamanho + 4, y + tamanho + 4), raio + 4,
              fundo=(*anel, 255), sombra=(*anel, 0.55, 26))
    retangulo(img, (x, y, x + tamanho, y + tamanho), raio, fundo=(*pal.foto_fundo, 255))
    dados = _baixar(url) if url else None
    if dados:
        foto = Image.open(BytesIO(dados)).convert("RGBA").resize((_s(tamanho), _s(tamanho)), Image.LANCZOS)
        mascara = Image.new("L", foto.size, 0)
        ImageDraw.Draw(mascara).rounded_rectangle((0, 0, foto.size[0] - 1, foto.size[1] - 1), _s(raio), fill=255)
        fundo_foto = _degrade_linear(foto.size, ((0, pal.foto_a), (1, pal.foto_b)), diagonal=True)
        fundo_foto.alpha_composite(foto)
        img.paste(fundo_foto, (_s(x), _s(y)), mascara)
    else:
        colar_icone(img, "pessoa", x + tamanho * 0.2, y + tamanho * 0.2, tamanho * 0.6)


def quantia(n: int) -> str:
    return f"{n:,}".replace(",", ".")


# ---------------------------------------------------------------- cartões do Discord

ESTADOS = {
    # estado: (texto do selo, degradê do selo, cor do anel, passo ativo, ícone)
    "confirmar": ("AGUARDANDO CONFIRMAÇÃO", ((0, VIOLETA), (1, (192, 38, 211))), ROXO, 0, "cadeado"),
    "fila": ("NA FILA", ((0, (82, 82, 110)), (1, (63, 63, 90))), (148, 138, 190), 1, "fila"),
    "enviando": ("ENVIANDO", ((0, VIOLETA), (1, (192, 38, 211))), ROXO, 2, "raio"),
    "aguardando_nick": ("AGUARDANDO OUTRO NICK", ((0, (120, 53, 15)), (1, (245, 158, 11))), (245, 158, 11), 2, "pessoa"),
    "concluido": ("ENVIO CONCLUÍDO", ((0, VERDE_ESCURO), (1, (34, 197, 94))), VERDE, 3, "ok"),
    "falhou": ("NÃO ENVIADO", ((0, VERMELHO_ESCURO), (1, (239, 68, 68))), VERMELHO, 3, "nao"),
    "cancelado": ("CANCELADO", ((0, (82, 82, 110)), (1, (63, 63, 90))), (148, 138, 190), 0, "nao"),
}
PASSOS = ("Confirmar", "Fila", "Enviando", "Concluído")


def cartao_envio(
    estado: str,
    exibicao: str,
    usuario: str,
    quantidade: int,
    foto: str = "",
    *,
    posicao: int | None = None,
    detalhe: str = "",
) -> bytes:
    """Cartão 1000x360 de um envio: pessoa, valor, estado e o caminho do pedido."""
    rotulo, paradas, anel, ativo, icone_estado = ESTADOS[estado]
    pal = _paleta()
    if estado in ("confirmar", "enviando"):
        paradas = ((0, pal.violeta), (1, pal.magenta))
        anel = pal.roxo
    elif estado in ("fila", "cancelado"):
        anel = pal.anel_fila
    if estado == "fila" and posicao:
        rotulo = f"NA FILA · #{posicao}"
    W, H = 1000, 360
    img = fundo_mm(W, H, brilhos=((0.2, 0.45, 380), (0.85, 0.2, 340)), semente=7)
    moldura(img)

    # marca
    colar_icone(img, "robux", 40, 30, 26)
    escrever(img, (76, 52), "SMOKING SENDER", fonte("oswald", 600, 18), (*pal.roxo_claro,), espaco=6)
    selo(img, rotulo, W - 40, 44, paradas=paradas, tamanho=16, ancora="r")

    # pessoa
    avatar(img, foto, 44, 92, 150, anel=anel)
    nome, f_nome = caber(exibicao or usuario, "inter", 800, 38, 340)
    escrever(img, (226, 150), nome, f_nome, TEXTO)
    escrever(img, (228, 186), f"@{usuario}", fonte("inter", 500, 22), MUDO)
    colar_icone(img, "enviar", 228, 206, 22)
    escrever(img, (258, 224), "Transferência de Robux pelo Plus", fonte("inter", 500, 17), (*MUDO,))

    # valor
    retangulo(img, (600, 84, W - 40, 250), 20, fundo=(*pal.painel, 240), borda=(*pal.roxo, 120),
              sombra=(0, 0, 0, 0.6, 24))
    escrever(img, (628, 122), "VALOR", fonte("oswald", 600, 17), MUDO, espaco=4)
    texto_valor = quantia(quantidade)
    valor, f_valor = caber(texto_valor, "oswald", 700, 76, 220)
    colar_icone(img, "robux", 626, 150, 62)
    largura = escrever(img, (702, 212), valor, f_valor, TEXTO, brilho=(*pal.roxo, 0.35))
    escrever(img, (712 + largura, 210), "Robux", fonte("inter", 600, 22), pal.roxo_claro)

    # caminho do pedido
    y = 302
    x0, x1 = 60, W - 60
    passo_x = [x0 + (x1 - x0) * i / (len(PASSOS) - 1) for i in range(len(PASSOS))]
    trilho = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(trilho).line((_s(x0), _s(y), _s(x1), _s(y)), fill=(255, 255, 255, 28), width=_s(4))
    img.alpha_composite(trilho)
    cor_feito = VERMELHO if estado == "falhou" else VERDE if estado == "concluido" else pal.roxo
    if ativo:
        feito = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ImageDraw.Draw(feito).line((_s(x0), _s(y), _s(passo_x[ativo]), _s(y)), fill=(*cor_feito, 255), width=_s(4))
        img.alpha_composite(feito.filter(ImageFilter.GaussianBlur(_s(3))))
        img.alpha_composite(feito)
    for i, (px, nome_passo) in enumerate(zip(passo_x, PASSOS)):
        if estado == "falhou" and i == 3:
            nome_passo = "Não enviado"
        passou = i <= ativo and estado != "cancelado"
        cor = cor_feito if passou else pal.passo_apagado
        r = 11 if i == ativo else 8
        retangulo(img, (px - r, y - r, px + r, y + r), r, fundo=(*cor, 255),
                  sombra=(*cor, 0.7 if i == ativo and passou else 0, 10))
        if i == ativo and passou:
            retangulo(img, (px - 4, y - 4, px + 4, y + 4), 4, fundo=(255, 255, 255, 255))
        ancora = "ls" if i == 0 else "rs" if i == len(PASSOS) - 1 else "ms"
        escrever(img, (px, y + 36), nome_passo, fonte("inter", 600 if passou else 500, 16),
                 TEXTO if passou else pal.texto_apagado, ancora=ancora)
    return finalizar(img)


def banner_menu(disponivel: int, contas: int, minimo: int = 10, fila: int = 0) -> bytes:
    """Banner do /menu no estilo do menu do Bot MM."""
    W, H = 1200, 520
    img = fundo_mm(W, H, brilhos=((0.78, 0.5, 520), (0.05, 1.0, 380)), semente=21)
    moldura(img)
    # losango grande apagado ao fundo (como no Bot MM)
    deco = Image.new("L", img.size, 0)
    dd = ImageDraw.Draw(deco)
    cx, cy, r = _s(470), _s(300), _s(250)
    for k, w in ((1.0, 70), (0.55, 50)):
        rr = r * k
        dd.line([(cx, cy - rr), (cx + rr, cy), (cx, cy + rr), (cx - rr, cy), (cx, cy - rr)], fill=255, width=_s(w), joint="curve")
    pal = _paleta()
    img.paste(Image.new("RGBA", img.size, (*pal.roxo, 255)), (0, 0), deco.point(lambda v: v * 10 // 255))

    colar_icone(img, "robux", 58, 52, 34)
    escrever(img, (106, 79), "SMOKING SENDER", fonte("oswald", 600, 22), pal.roxo_claro, espaco=7)
    escrever(img, (54, 186), "Envio de", fonte("inter", 800, 84), TEXTO, brilho=(255, 255, 255, 0.12))
    escrever(img, (54, 278), "Robux", fonte("inter", 800, 84), degrade=pal.degrade_titulo, brilho=(*pal.roxo, 0.35))
    escrever(img, (58, 326), "Pelo Roblox Plus, direto para o @username.", fonte("inter", 500, 23), (*MUDO,))

    itens = (
        ("raio", "Envio automático", "escolhe as contas e envia sozinho"),
        ("escudo", "Conferência dupla", "nick e valor checados antes de enviar"),
        ("recibo", "Comprovante", "print das transações no final"),
    )
    for i, (ic, titulo, sub) in enumerate(itens):
        y = 362 + i * 50
        caixa_icone(img, ic, 56, y, 40)
        escrever(img, (110, y + 18), titulo, fonte("inter", 700, 20), TEXTO)
        escrever(img, (110, y + 38), sub, fonte("inter", 500, 15), (*MUDO,))

    # painel do saldo
    px0, py0, px1, py1 = 690, 120, 1150, 420
    retangulo(img, (px0, py0, px1, py1), 24, fundo=(*pal.painel, 242), borda=(*pal.roxo, 150), largura=2,
              sombra=(*pal.roxo, 0.35, 40))
    colar_icone(img, "carteira", px0 + 32, py0 + 30, 30)
    escrever(img, (px0 + 76, py0 + 56), "DISPONÍVEL", fonte("oswald", 600, 26), TEXTO, espaco=4)
    escrever(img, (px1 - 30, py0 + 54), "para enviar agora", fonte("inter", 500, 17), (*MUDO,), ancora="rs")
    valor, f_valor = caber(quantia(disponivel), "oswald", 700, 92, 300)
    colar_icone(img, "robux", px0 + 30, py0 + 104, 76)
    largura = escrever(img, (px0 + 122, py0 + 178), valor, f_valor, TEXTO, brilho=(*pal.roxo, 0.35))
    escrever(img, (px0 + 134 + largura, py0 + 176), "Robux", fonte("inter", 600, 24), pal.roxo_claro)
    retangulo(img, (px0 + 22, py0 + 206, px1 - 22, py0 + 207), 0, fundo=(255, 255, 255, 22))
    colar_icone(img, "pessoa", px0 + 30, py0 + 228, 24)
    escrever(img, (px0 + 66, py0 + 248), f"{contas} conta(s) com Plus prontas", fonte("inter", 500, 19), (*MUDO,))
    selo(img, f"MÍN. {minimo}", px1 - 30, py0 + 241, tamanho=17, ancora="r")
    if fila:
        selo(img, f"{fila} NA FILA", px1 - 30, py0 - 2, tamanho=15, ancora="r",
             paradas=((0, (82, 82, 110)), (1, (63, 63, 90))))
    return finalizar(img)


if __name__ == "__main__":
    pasta = Path(__file__).resolve().parent / "logs" / "previa-imagens"
    pasta.mkdir(parents=True, exist_ok=True)
    (pasta / "menu.png").write_bytes(banner_menu(504, 2, fila=1))
    foto = "https://tr.rbxcdn.com/30DAY-AvatarHeadshot-6B0B8727BFD8CE459683F8AF7EA6EFE0-Png/150/150/AvatarHeadshot/Png/noFilter"
    for estado in ESTADOS:
        (pasta / f"envio-{estado}.png").write_bytes(
            cartao_envio(estado, "Cliente", "conta_exemplo", 1250, foto, posicao=2)
        )
    folha = Image.new("RGBA", (len(ICONES) * 150, 170), (49, 51, 56, 255))
    for i, nome in enumerate(ICONES):
        folha.alpha_composite(icone(nome, 128), (i * 150 + 11, 8))
        ImageDraw.Draw(folha).text((i * 150 + 75, 150), nome, fill=(220, 220, 230), anchor="mm",
                                   font=ImageFont.truetype(str(FONTES / "inter-latin-500-normal.woff"), 18))
    folha.save(pasta / "icones.png")
    print(pasta)
