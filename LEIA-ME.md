# Smoking Loja - bot de entrega para a sua loja (Discloud)

Este é o bot de loja que entrega Robux e cobra o pagamento automático, usando a
API do Smoking Delivery. Você hospeda ele no seu próprio Discloud, com a sua
conta, a sua loja e o seu gateway de pagamento.

## O que você precisa antes

1. Um bot do Discord criado no Developer Portal (com o token).
2. O seu ID de usuário do Discord (ative o Modo Desenvolvedor e copie).
3. A sua API key do Smoking Delivery.
4. Uma conta no Discloud com um plano que tenha pelo menos 512 MB de RAM.

## Passo a passo

1. Abra o arquivo `.env.exemplo`, preencha os valores e salve como `.env`.
2. Faça o upload desta pasta inteira (com o `.env`) no Discloud.
   - O `discloud.config` já aponta `MAIN=bot.py` e Python 3.12.
3. Quando o bot subir, chame **/gateway** no Discord (só você, o dono, usa) e
   configure o token do seu gateway (PushinPay ou Mercado Pago). O token é
   digitado numa janela e some; nunca fica no histórico.
4. Monte a sua loja normalmente pelos comandos do bot.

## Atualizações (IMPORTANTE para não perder dados)

O que você NÃO envia num novo upload continua como está no servidor. Então, da
segunda vez em diante, **não suba o `.env`** (ele já está no `.discloudignore`)
nem a pasta `dados/`. Assim o token do gateway, os pedidos e a sua configuração
são preservados. De vez em quando, use o backup do Discloud para guardar uma
cópia dos seus dados.

## O que este bot NÃO faz

Ele não controla contas, nem instâncias, nem faz login por navegador: tudo isso
é do Smoking Delivery, pela API. Este bot cuida só da sua loja, da cobrança e de
pedir a entrega.
