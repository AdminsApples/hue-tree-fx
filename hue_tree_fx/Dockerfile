FROM ghcr.io/home-assistant/base:latest

RUN apk add --no-cache python3 py3-pip \
 && python3 -m venv /venv \
 && /venv/bin/pip install --no-cache-dir hue-entertainment aiomqtt aiohttp

COPY app /app_src/app
COPY run.sh /run.sh
RUN chmod a+x /run.sh
WORKDIR /app_src
CMD ["/run.sh"]
