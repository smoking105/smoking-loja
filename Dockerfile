# Receita do Smoking Loja no Discloud (MAIN=Dockerfile no discloud.config).
# Sem apt-get: todas as bibliotecas vêm prontas do pip, nada é compilado.
FROM python:3.12-slim

RUN (getent passwd 1000 >/dev/null || useradd -u 1000 -m appuser) \
  && mkdir -p /app /home/discloud \
  && chown -R 1000:1000 /app /home/discloud

WORKDIR /app
COPY --chown=1000:1000 requirements.txt .
RUN pip install --no-cache-dir --only-binary=:all: -r requirements.txt
COPY --chown=1000:1000 . .

USER 1000
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 HOME=/home/discloud MODO_CLIENTE=1 PAINEL=0

# Só /home/discloud sobrevive a reinício e atualização. O código novo é copiado para lá a
# cada início, e o bot roda de lá: dados/, logs/ e o .env do /gateway nunca se perdem.
WORKDIR /home/discloud
CMD ["sh", "-c", "[ -f .env ] && rm -f /app/.env; cp -r /app/. . && exec python bot.py"]
