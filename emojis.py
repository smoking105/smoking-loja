"""Emojis do bot no estilo do Bot MM: traço com degradê e brilho (imagens.py).

plus_*  envio (roxo, como antes)
loja_*  loja dos clientes (azul-céu -> violeta -> rosa, desenhos próprios)
"""

from __future__ import annotations

import hashlib

from imagens import emoji_png

# nome do emoji no Discord -> ícone desenhado em imagens.ICONES
DESENHOS = {
    "plus_envio": "enviar",
    "plus_pessoa": "pessoa",
    "plus_robux": "robux",
    "plus_ok": "ok",
    "plus_nao": "nao",
    "plus_espera": "espera",
    "plus_fila": "fila",
    "plus_pin": "cadeado",
    "plus_conta": "carteira",
    "plus_raio": "raio",
}
DESENHOS_LOJA = {
    "loja_carrinho": "carrinho",
    "loja_pix": "pix",
    "loja_mais": "mais",
    "loja_menos": "menos",
    "loja_lixo": "lixo",
    "loja_sacola": "sacola",
    "loja_calc": "calculadora",
    "loja_presente": "presente",
    "loja_dinheiro": "dinheiro",
    "loja_estoque": "caixa",
    "loja_tempo": "relogio",
    "loja_ok": "selo_ok",
    "loja_robux": "robux",
    "loja_pessoa": "pessoa",
    "loja_estrela": "estrela",
}
NOMES = tuple(DESENHOS) + tuple(DESENHOS_LOJA)


def imagens() -> dict[str, bytes]:
    """Desenha os emojis com o tema escolhido no /painel (loja e envio têm o seu)."""
    import personalizar

    paradas_envio, brilho_envio = personalizar.degrade("envio")
    paradas_loja, brilho_loja = personalizar.degrade("loja")
    saida = {nome: emoji_png(icone, paradas_envio, brilho_envio) for nome, icone in DESENHOS.items()}
    saida.update({nome: emoji_png(icone, paradas_loja, brilho_loja) for nome, icone in DESENHOS_LOJA.items()})
    return saida


def assinatura(dados: bytes) -> str:
    """Muda quando o desenho muda: o bot troca o emoji publicado no Discord."""
    return hashlib.sha256(dados).hexdigest()[:16]
