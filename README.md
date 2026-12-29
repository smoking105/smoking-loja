# Smoking Loja

Bot de loja para Discord que **entrega Robux e cobra o pagamento automático**,
usando a API do Smoking Delivery. Você hospeda no seu próprio Discloud, com a sua
conta, a sua loja e o seu gateway de pagamento.

## Como usar (Discloud)

**Baixe o arquivo pronto `SmokingLoja.zip` da última versão:**

> https://github.com/smoking105/smoking-loja/releases/latest/download/SmokingLoja.zip

> ⚠️ **NÃO use o botão verde "Code → Download ZIP".** Ele embrulha tudo numa
> subpasta e o Discloud recusa com "discloud.config não encontrado". Use sempre o
> `SmokingLoja.zip` da Release (link acima).

1. Baixe o `SmokingLoja.zip` pelo link acima.
2. No Discloud, suba esse `.zip` **sem descompactar** e configure as **variáveis**
   abaixo (painel do Discloud).
3. Quando o bot subir, configure pelo Discord (só o dono):
   - `/painel`: preços e **taxas** da loja
   - `/gateway`: escolhe e configura o **gateway de pagamento**
   - `/prioridade`: liga/desliga a **entrega prioritária**

> **Alternativa sem zip:** se o repositório for seu, no painel do Discloud clique em
> **+ Upload → GitHub**, escolha o repositório e a branch. O Discloud puxa direto
> (o `discloud.config` já fica na raiz), sem precisar baixar nada.

## Variáveis (no painel do Discloud)

### Obrigatórias
| Variável | Valor |
|---|---|
| `MODO_CLIENTE` | `1` |
| `PAINEL` | `0` |
| `DISCORD_TOKEN` | token do seu bot do Discord |
| `DISCORD_OWNER_ID` | seu ID de usuário do Discord |
| `DELIVERY_API_KEY` | sua API key do Smoking Delivery |
| **um gateway de pagamento** | configure pelo `/gateway` no Discord, ou pelas variáveis do gateway escolhido (abaixo) |

### Opcionais
| Variável | Para quê |
|---|---|
| `GATEWAY` | qual gateway usar: `pushinpay` (padrão), `mercadopago`, `eclipsepay`, `sharpify` ou `inter` |
| `DELIVERY_PRIORIDADE` | `1` liga a entrega prioritária (ou use `/prioridade`) |

## Gateways de pagamento

Você escolhe um no `/gateway` (menu + janela pra colar os dados). As variáveis de
cada um, se preferir configurar direto no Discloud:

| Gateway | Variáveis |
|---|---|
| PushinPay | `PUSHINPAY_TOKEN` |
| Mercado Pago | `MERCADOPAGO_TOKEN` (e `MERCADOPAGO_EMAIL` opcional) |
| Eclipse Pay | `ECLIPSEPAY_URL`, `ECLIPSEPAY_TOKEN` |
| Sharpify | `SHARPIFY_CLIENT_ID`, `SHARPIFY_CLIENT_SECRET` |
| Banco Inter | `INTER_CLIENT_ID`, `INTER_CLIENT_SECRET`, `INTER_CHAVE` + certificado (`INTER_CERT`, `INTER_KEY`, `INTER_KEY_SENHA`) |

O Banco Inter precisa de um **certificado em arquivo**: suba o arquivo junto e
aponte `INTER_CERT`/`INTER_KEY` pra ele (o resto o `/gateway` configura).

O `discloud.config` já vem pronto (`TYPE=bot`, `MAIN=Dockerfile`, RAM 512 MB). O `Dockerfile`
que vem no zip instala tudo. Se o Discloud perguntar o arquivo principal, escolha
**Dockerfile**, não `bot.py`.

## Atualizações (não perca dados)

Preços, pedidos, saldo e o gateway ficam na pasta `/home/discloud`, que o Discloud mantém ao
reiniciar e ao atualizar. Para atualizar, suba o `SmokingLoja.zip` novo **no mesmo app**. Se
você apagar o app, os dados vão junto. Faça backup pelo Discloud de vez em quando.

## O que este bot NÃO faz

Não controla contas, não usa instâncias e não faz login por navegador. Isso tudo
é do Smoking Delivery, pela API. Aqui é só a sua loja, a cobrança e o pedido de
entrega.
