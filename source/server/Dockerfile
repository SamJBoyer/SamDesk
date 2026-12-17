# SamDesk server: the public entrance. One process (server.py) receives GitHub
# webhooks and runs ngrok to publish them.
#
# The image holds the runtime only: a stock Python and the ngrok agent copied
# from ngrok's own image. server.py is bind-mounted by docker-compose.yml, so
# editing it does not rebuild this image. Pin the agent here; an old agent is
# refused by ngrok's service.

FROM ngrok/ngrok:3 AS ngrok

FROM python:3.13-slim

COPY --from=ngrok /bin/ngrok /usr/local/bin/ngrok
# The agent's local API stays on this container's loopback.
COPY ngrok.yml /etc/samdesk/ngrok.yml

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
ENTRYPOINT ["python", "/app/server.py"]
