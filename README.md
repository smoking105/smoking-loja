# Smoking Loja

Bot de loja para Discord que **entrega Robux e cobra o pagamento automático**,
usando a API do Smoking Delivery. Você hospeda no seu próprio Discloud, com a sua
conta, a sua loja e o seu gateway de pagamento.

## Como usar (Discloud)

1. Baixe este projeto: botão **Code → Download ZIP** (ou o link direto
   `.../archive/refs/heads/main.zip`).
2. No Discloud, suba a pasta e configure as **variáveis** abaixo (painel do Discloud).
3. Quando o bot subir, configure pelo Discord (só o dono):
   - `/painel` — preços e **taxas** da loja
   - `/gateway` — token do pagamento (PushinPay ou Mercado Pago)
   - `/prioridade` — liga/desliga a **entrega prioritária**

## Variáveis (no painel do Discloud)

### Obrigatórias
| Variável | Valor |
|---|---|
| `MODO_CLIENTE` | `1` |
| `PAINEL` | `0` |
| `DISCORD_TOKEN` | token do seu bot do Discord |
| `DISCORD_OWNER_ID` | seu ID de usuário do Discord |
| `DELIVERY_API_KEY` | sua API key do Smoking Delivery |
| **uma de pagamento** | `PUSHINPAY_TOKEN` **ou** `MERCADOPAGO_TOKEN` (ou configure depois pelo `/gateway`) |

### Opcionais
| Variável | Para quê |
|---|---|
| `GATEWAY` | qual gateway usar (`pushinpay` é o padrão, ou `mercadopago`) |
| `MERCADOPAGO_EMAIL` | e-mail do comprador (Mercado Pago) |
| `DELIVERY_PRIORIDADE` | `1` liga a entrega prioritária (ou use `/prioridade`) |

O `discloud.config` já vem pronto (`TYPE=bot`, `MAIN=bot.py`, Python 3.12, RAM 512 MB).

## Atualizações (não perca dados)

O que você **não** reenvia continua no servidor. Da segunda vez em diante, não
suba o `.env` nem a pasta `dados/` (o `.discloudignore` já cuida do `.env`).
Faça backup pelo Discloud de vez em quando.

## O que este bot NÃO faz

Não controla contas, não usa instâncias e não faz login por navegador — isso tudo
é do Smoking Delivery, pela API. Aqui é só a sua loja, a cobrança e o pedido de
entrega.
