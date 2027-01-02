# SMK Market

Bot de loja para Discord que **entrega Robux e cobra o pagamento automático**,
usando a API do SMK automations. Você hospeda no seu próprio Discloud, com a sua
conta, a sua loja e o seu gateway de pagamento.

## Como usar (Discloud)

**Baixe o arquivo pronto `SMKMarket.zip` da última versão:**

> https://github.com/smoking105/smoking-loja/releases/latest/download/SMKMarket.zip

> ⚠️ **NÃO use o botão verde "Code → Download ZIP".** Ele embrulha tudo numa
> subpasta e o Discloud recusa com "discloud.config não encontrado". Use sempre o
> `SMKMarket.zip` da Release (link acima).

1. Baixe o `SMKMarket.zip` pelo link acima.
2. No Discloud, suba esse `.zip` **sem descompactar** e configure as **variáveis**
   abaixo (painel do Discloud).
3. Quando o bot subir, configure pelo Discord (só o dono):
   - `/painel`: preços e **taxas** da loja
   - `/gateway`: escolhe e configura o **gateway de pagamento**
   - `/prioridade`: liga/desliga a **entrega prioritária**
   - `/market` ativa ou desativa a compra automática do que faltar. Começa desligado.
   - `/pedidos` abre a fila privada com filtros, consulta de Pix e opções de entrega.
   - `/carteiras` abre o extrato e os ajustes de um cliente. Use `10,00` para creditar reais ou `-200 rbx` para retirar Robux.

### Fornecedores opcionais

Na chave de API do Delivery mantenha as permissões anteriores e habilite também
`market:read`, `market:buy`, `stock:read` e `tasks:write`. A autorização de compra permite gastar
o saldo disponível da conta vinculada. Em **Market → Comprar** no painel SMK, salve o K da conta. No Discord, use **/painel → Market** para consultar, ativar ou desligar. Cada compra deve deixar R$ 5,00 para taxas.
Informe o preço máximo por mil em reais. Taxas de envio repassadas pelo vendedor são cobradas à parte.

Em uma venda de 1.000 Robux com 600 próprios, o bot busca os outros 400 entre os fornecedores
de menor preço anunciado, combinando ofertas se necessário. Cada transferência exige ao menos
10 Robux. O estoque é consultado antes de cobrar e reservado no Delivery ao enviar o pedido pago.
Envios manuais não compram de terceiros. As entregas combinadas usam a fila normal.

Em `/pedidos`, confira o histórico antes de reenviar, converter em saldo ou confirmar uma entrega
manual. **Já entreguei** encerra o pedido sem enviar Robux novamente.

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
| `DELIVERY_API_KEY` | sua API key do SMK automations |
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

## Cupons e divulgadores

Tudo pelo Discord, sem mexer em arquivo.

**Dono, no `/painel`:**
- **Cupons**: criar, editar, ativar, desativar e apagar. Dá para limitar o total de usos, os usos por
  pessoa e a validade, e ver quanto cada cupom vendeu.
- **Divulgadores**: adicionar a pessoa, escolher a comissão dela, criar o cupom dela e ver as vendas.
  Também dá para dar bônus, descontar uma venda devolvida, pausar e remover.
- **Divulgadores > Saques**: quem pediu, quanto e a chave PIX. Você faz o PIX no seu banco e clica em
  **Já paguei**. O bot não envia PIX sozinho.
- **Divulgadores > Configurar**: comissão padrão (começa em 10%) e saque mínimo (começa em R$ 10,00).

**Divulgador, no `/comissao`:** cupons, vendas, quanto tem para receber, histórico, saque por PIX e uso
da comissão como saldo na loja.

**Como a comissão é calculada:** sobre o valor já com o desconto, sem a taxa do PIX. Ela aparece como
**a liberar** quando o cliente paga e fica **disponível** quando o pedido é entregue. Compra com o próprio
cupom ganha o desconto, mas não gera comissão. Cupom que já existia continua igual: para pagar comissão
nele, abra o cupom e escolha o divulgador. Vale para as vendas dali em diante.

> Depois de atualizar para a v1.2, não volte para uma versão anterior: ela não lê os pedidos novos.

## Atualizações (não perca dados)

Preços, pedidos, saldo e o gateway ficam na pasta `/home/discloud`, que o Discloud mantém ao
reiniciar e ao atualizar. Para atualizar, suba o `SMKMarket.zip` novo **no mesmo app**. Se
você apagar o app, os dados vão junto. Faça backup pelo Discloud de vez em quando.

## O que este bot NÃO faz

Não controla contas, não usa instâncias e não faz login por navegador. Isso tudo
é do SMK automations, pela API. Aqui é só a sua loja, a cobrança e o pedido de
entrega.
