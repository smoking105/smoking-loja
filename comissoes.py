"""Divulgadores: comissão por cupom, saque e números de venda.

A comissão nunca é creditada em lugar nenhum: ela é somada dos próprios pedidos. Pedido entregue
libera, pedido pago ainda não entregue fica a liberar. Assim não dá para contar a mesma venda duas
vezes, nem perder uma se o bot cair no meio. Só saques e ajustes ficam em dados/comissoes.json.

O bot não envia PIX: o dono paga por fora e marca o saque como pago.
"""

from __future__ import annotations

import json
import secrets
import time
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

import loja
import precos
from fluxo import EnvioErro

ARQUIVO = loja.ARQUIVO.with_name("comissoes.json")
CONFIG_PADRAO = {"comissao_pontos": 1000, "saque_minimo": 1000}  # 10% e R$ 10,00
SEGURAM = ("pendente", "creditando", "pago")  # saque recusado devolve o valor
# A mesma trava dos pedidos: ver o disponível e gravar o saque é uma coisa só.
_trava = loja._trava
_dados: dict | None = None


def _ler() -> dict:
    global _dados
    if _dados is None:
        dados = {"config": {}, "divulgadores": {}, "saques": [], "ajustes": []}
        try:
            bruto = json.loads(ARQUIVO.read_text(encoding="utf-8-sig"))
            for chave, padrao in dados.items():
                valor = bruto.get(chave, padrao)
                if not isinstance(valor, type(padrao)):
                    raise ValueError(f"{chave} inválido")
                dados[chave] = valor
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as exc:
            raise EnvioErro(f"Não foi possível carregar {ARQUIVO.name}: {exc}. O arquivo foi preservado.") from exc
        _dados = dados
    return _dados


def _salvar() -> None:
    global _dados
    ARQUIVO.parent.mkdir(parents=True, exist_ok=True)
    temporario = ARQUIVO.with_suffix(".tmp")
    try:
        temporario.write_text(json.dumps(_ler(), ensure_ascii=False, indent=1), encoding="utf-8")
        temporario.replace(ARQUIVO)
    except OSError as exc:
        _dados = None  # a memória não pode ficar na frente do que está gravado
        raise EnvioErro("Não consegui gravar as comissões agora. Tente de novo.") from exc


def _log(texto: str) -> None:
    from registro import passo

    passo(f"Comissão: {texto}")


# ---------------------------------------------------------------- porcentagem


def ler_pontos(texto: str) -> int:
    """'12,5' ou '12,5%' -> 1250. EnvioErro fora de 0,01% a 99,99%."""
    try:
        pontos = Decimal(str(texto).replace("%", "").strip().replace(",", ".")) * 100
    except InvalidOperation:
        raise EnvioErro("Digite a comissão em %, ex.: 10 ou 12,5.") from None
    if not pontos.is_finite() or not 1 <= pontos <= 9999 or pontos != int(pontos):
        raise EnvioErro("A comissão vai de 0,01% a 99,99%, com até duas casas decimais.")
    return int(pontos)


def texto_pontos(pontos: int) -> str:
    return f"{Decimal(pontos) / 100:f}".replace(".", ",") + "%"


def config(nome: str) -> int:
    with _trava:
        return int(_ler()["config"].get(nome, CONFIG_PADRAO[nome]))


def mudar_config(comissao_pontos: int, saque_minimo: int) -> None:
    if saque_minimo < 1:
        raise EnvioErro("O saque mínimo precisa ser maior que zero.")
    with _trava:
        _ler()["config"] = {"comissao_pontos": int(comissao_pontos), "saque_minimo": int(saque_minimo)}
        _salvar()


# ---------------------------------------------------------------- divulgadores


def obter(divulgador_id: int) -> dict | None:
    with _trava:
        dados = _ler()["divulgadores"].get(str(divulgador_id))
        return dict(dados) if dados else None


def listar() -> list[int]:
    """Do mais novo para o mais antigo."""
    with _trava:
        pessoas = _ler()["divulgadores"]
        return [int(i) for i in sorted(pessoas, key=lambda i: -float(pessoas[i].get("criado") or 0))]


def adicionar(divulgador_id: int, nome: str, pontos: int | None = None) -> None:
    with _trava:
        pessoas = _ler()["divulgadores"]
        if str(divulgador_id) in pessoas:
            raise EnvioErro("Essa pessoa já é divulgadora.")
        pessoas[str(divulgador_id)] = {
            "nome": (nome or str(divulgador_id))[:60], "ativo": True, "criado": time.time(),
            "comissao_pontos": int(pontos or config("comissao_pontos")),
        }
        _salvar()
        _log(f"{divulgador_id} virou divulgador.")


def _mudar(divulgador_id: int, **mudancas) -> None:
    with _trava:
        dados = _ler()["divulgadores"].get(str(divulgador_id))
        if dados is None:
            raise EnvioErro("Divulgador não encontrado.")
        dados.update(mudancas)
        _salvar()


def mudar_comissao(divulgador_id: int, pontos: int) -> None:
    _mudar(divulgador_id, comissao_pontos=int(pontos))


def definir_ativo(divulgador_id: int, ativo: bool) -> None:
    _mudar(divulgador_id, ativo=bool(ativo))


def remover(divulgador_id: int) -> None:
    """Só sem dinheiro parado. Os cupons ficam, sem divulgador."""
    with _trava:
        if obter(divulgador_id) is None:
            raise EnvioErro("Divulgador não encontrado.")
        r = resumo(divulgador_id)
        if r.disponivel or r.a_liberar or r.em_saque:
            raise EnvioErro("Essa pessoa ainda tem comissão ou venda para entregar. Zere o disponível antes de remover, ou pause.")
        do_divulgador = cupons(divulgador_id)
        if any(not c.pontos for c in do_divulgador):
            raise EnvioErro("Essa pessoa tem cupom com desconto 0. Apague esse cupom antes de remover.")
        for cupom in do_divulgador:
            loja.vincular_cupom(cupom.codigo, 0)
        _ler()["divulgadores"].pop(str(divulgador_id))
        _salvar()
        _log(f"{divulgador_id} deixou de ser divulgador.")


def cupons(divulgador_id: int) -> list[loja.Cupom]:
    return [c for c, _u, _r in reversed(loja.listar_cupons()) if c.divulgador_id == divulgador_id]


def pontos_do_cupom(cupom: loja.Cupom) -> int:
    """Porcentagem que vale agora. 0 se o divulgador está pausado ou saiu."""
    pessoa = obter(cupom.divulgador_id) if cupom.divulgador_id else None
    if not pessoa or not pessoa.get("ativo", True):
        return 0
    return int(cupom.comissao_pontos or pessoa["comissao_pontos"])


# ---------------------------------------------------------------- números


@dataclass
class Resumo:
    vendas: int = 0
    clientes: int = 0
    vendido: int = 0        # sem a taxa do PIX
    ganho: int = 0          # comissão das vendas entregues
    ganho_30d: int = 0
    a_liberar: int = 0      # pago, ainda não entregue
    em_analise: int = 0     # pedido com problema: só libera se a loja conseguir entregar
    ajustes: int = 0
    em_saque: int = 0
    sacado: int = 0

    @property
    def disponivel(self) -> int:
        """Pode ficar negativo por um ajuste; as próximas vendas cobrem."""
        return self.ganho + self.ajustes - self.em_saque - self.sacado


def _vendas(divulgador_id: int) -> list[loja.Pedido]:
    return [p for p in loja._carregar().values() if p.divulgador_id == divulgador_id and p.pago_em]


def resumo(divulgador_id: int) -> Resumo:
    r = Resumo()
    chave, mes = str(divulgador_id), time.time() - 30 * 86400
    with _trava:
        clientes = set()
        for p in _vendas(divulgador_id):
            if p.estado != "entregue":
                if p.estado == "pago":
                    r.a_liberar += p.comissao_centavos
                elif p.estado == "problema":
                    r.em_analise += p.comissao_centavos
                continue
            r.vendas += 1
            r.vendido += p.comissao_base
            r.ganho += p.comissao_centavos
            clientes.add(p.cliente_id)
            if p.pago_em >= mes:
                r.ganho_30d += p.comissao_centavos
        r.clientes = len(clientes)
        r.ajustes = sum(int(a["centavos"]) for a in _ler()["ajustes"] if a["divulgador"] == chave)
        for s in _ler()["saques"]:
            if s["divulgador"] == chave and s["estado"] in SEGURAM:
                if s["estado"] == "pendente":
                    r.em_saque += int(s["centavos"])
                else:
                    r.sacado += int(s["centavos"])
    return r


def historico(divulgador_id: int, limite: int = 15) -> list[tuple[float, int, str]]:
    """(quando, centavos com sinal, texto), do mais novo ao mais antigo. Não diz quem comprou."""
    chave, linhas = str(divulgador_id), []
    with _trava:
        for p in _vendas(divulgador_id):
            if p.estado == "entregue":
                linhas.append((p.pago_em, p.comissao_centavos, f"Venda de {precos.reais(p.comissao_base / 100)} com `{p.cupom}`"))
        for a in _ler()["ajustes"]:
            if a["divulgador"] == chave:
                linhas.append((a["quando"], int(a["centavos"]), f"Ajuste da loja: {a['motivo']}"))
        for s in _ler()["saques"]:
            if s["divulgador"] == chave:
                para = "para a carteira" if s["forma"] == "carteira" else "por PIX"
                nome = {"pendente": "esperando a loja pagar", "pago": "pago", "creditando": "entrando na carteira"}
                estado = nome.get(s["estado"], f"recusado: {s.get('nota') or 'sem motivo'}")
                valor = 0 if s["estado"] == "recusado" else -int(s["centavos"])
                linhas.append((s["criado"], valor, f"Saque {s['id']} de {precos.reais(s['centavos'] / 100)} {para} ({estado})"))
    return sorted(linhas, key=lambda i: -i[0])[:limite]


# ---------------------------------------------------------------- saque e ajuste


def _reservar(divulgador_id: int, centavos: int, forma: str, estado: str, chave: str = "") -> dict:
    """Chame com a trava. O valor sai do disponível na hora."""
    if obter(divulgador_id) is None:
        raise EnvioErro("Você não é divulgador desta loja.")
    livre = resumo(divulgador_id).disponivel
    if centavos <= 0:
        raise EnvioErro("O valor precisa ser maior que zero.")
    if centavos > livre:
        raise EnvioErro(f"Você tem {precos.reais(max(0, livre) / 100)} disponíveis.")
    saque = {
        "id": "CM-" + secrets.token_hex(3).upper(), "divulgador": str(divulgador_id), "centavos": int(centavos),
        "forma": forma, "chave": chave, "estado": estado, "criado": time.time(), "fechado": 0, "nota": "",
    }
    _ler()["saques"].append(saque)
    _salvar()
    return saque


def pedir_saque(divulgador_id: int, centavos: int, chave: str) -> dict:
    """PIX: fica pendente até o dono pagar por fora e marcar."""
    chave = " ".join(str(chave or "").replace("`", "").split())
    if not 5 <= len(chave) <= 140:
        raise EnvioErro("Informe uma chave PIX válida.")
    with _trava:
        minimo = config("saque_minimo")
        if centavos < minimo:
            raise EnvioErro(f"O saque mínimo é {precos.reais(minimo / 100)}.")
        if any(s["divulgador"] == str(divulgador_id) and s["estado"] == "pendente" for s in _ler()["saques"]):
            raise EnvioErro("Você já tem um saque esperando a loja pagar.")
        saque = _reservar(divulgador_id, centavos, "pix", "pendente", chave)
        _log(f"saque {saque['id']} de {precos.reais(centavos / 100)} pedido por {divulgador_id}.")
        return dict(saque)


def usar_na_loja(divulgador_id: int, centavos: int) -> dict:
    """A comissão vira saldo na carteira da loja, na hora."""
    with _trava:
        saque = _reservar(divulgador_id, centavos, "carteira", "creditando")
        _creditar(saque)
        return dict(saque)


def _creditar(saque: dict) -> None:
    import saldo

    # A ref impede somar de novo se o bot caiu entre o crédito e a gravação do saque.
    saldo.creditar(int(saque["divulgador"]), int(saque["centavos"]), "Comissão de divulgador", ref=f"comissao:{saque['id']}")
    saque["estado"], saque["fechado"] = "pago", time.time()
    _salvar()


def retomar() -> None:
    """Ao ligar: termina o que ficou no meio do caminho para a carteira."""
    with _trava:
        for saque in list(_ler()["saques"]):
            if saque["estado"] == "creditando":
                _creditar(saque)


def saques_pendentes() -> list[dict]:
    """O mais antigo primeiro."""
    with _trava:
        return [dict(s) for s in _ler()["saques"] if s["estado"] == "pendente"]


def ultima_chave(divulgador_id: int) -> str:
    with _trava:
        chaves = [s["chave"] for s in _ler()["saques"] if s["divulgador"] == str(divulgador_id) and s["chave"]]
    return chaves[-1] if chaves else ""


def fechar_saque(saque_id: str, pago: bool, nota: str = "") -> dict:
    """Dono: já pagou por fora, ou recusa (o valor volta para o disponível)."""
    with _trava:
        saque = next((s for s in _ler()["saques"] if s["id"] == saque_id), None)
        if saque is None:
            raise EnvioErro("Saque não encontrado.")
        if saque["estado"] != "pendente":
            raise EnvioErro("Esse saque já foi resolvido.")
        saque.update(estado="pago" if pago else "recusado", fechado=time.time(), nota=nota.strip()[:200])
        _salvar()
        _log(f"saque {saque_id} {saque['estado']}.")
        return dict(saque)


def ajustar(divulgador_id: int, centavos: int, motivo: str) -> int:
    """Bônus (+) ou desconto (-), ex.: venda devolvida. Devolve o disponível."""
    if not centavos:
        raise EnvioErro("Informe um valor diferente de zero.")
    with _trava:
        if obter(divulgador_id) is None:
            raise EnvioErro("Divulgador não encontrado.")
        _ler()["ajustes"].append({
            "divulgador": str(divulgador_id), "centavos": int(centavos),
            "motivo": (motivo.strip() or "sem motivo")[:100], "quando": time.time(),
        })
        _salvar()
        _log(f"ajuste de {precos.reais(centavos / 100)} em {divulgador_id}.")
        return resumo(divulgador_id).disponivel


# ---------------------------------------------------------------- aviso de venda


def para_avisar() -> list[loja.Pedido]:
    """Vendas liberadas que o divulgador ainda não soube. Marca antes de mandar: nunca avisa duas vezes."""
    with _trava:
        novas = [
            p for p in loja._carregar().values()
            if p.estado == "entregue" and p.comissao_centavos and p.divulgador_id and not p.comissao_avisada
        ]
        for p in novas:
            p.comissao_avisada = True
        if novas:
            loja._salvar()
    return novas
