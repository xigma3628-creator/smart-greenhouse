# syntax=docker/dockerfile:1
# server 目标：Python 生产运行 + Node/aedes 开发 broker 降级能力。
FROM python:3.12-slim-bookworm AS server

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONUTF8=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends nodejs npm mosquitto-clients \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY server/requirements.txt ./server/requirements.txt
RUN python -m pip install --upgrade pip \
    && python -m pip install -r server/requirements.txt

# 仅安装 broker 运行依赖；不打包 Electron/esbuild。容器内也可执行：
# MQTT_PORT=1883 node tools/dev_broker.mjs
RUN npm install --no-save --omit=dev aedes@1.2.0 \
    && npm cache clean --force

COPY server/*.py ./server/
COPY server/config.yaml ./server/config.yaml
COPY edge/*.py ./edge/
COPY edge/config.yaml ./edge/config.yaml
COPY edge/drivers/*.py ./edge/drivers/
COPY edge/rules/ ./edge/rules/
COPY tools/dev_broker.mjs ./tools/dev_broker.mjs
COPY index.html styles.css app.js manifest.webmanifest sw.js ./
COPY assets/ ./assets/

# mqtt-init 使用 mosquitto_passwd 生成真实密码文件，并把 ACL 模板中的用户名
# 替换为 env 值。密码文件属主必须与 eclipse-mosquitto 镜像的 mosquitto 用户一致。
RUN printf '%s\n' \
    '#!/bin/sh' \
    'set -eu' \
    ': "${MQTT_USERNAME:?MQTT_USERNAME is required}"' \
    ': "${MQTT_PASSWORD:?MQTT_PASSWORD is required}"' \
    'python -c "import os; n=os.environ[\"MQTT_USERNAME\"]; assert n and not any(c in n for c in \"\\r\\n #+\"), \"unsafe MQTT_USERNAME\""' \
    'umask 077' \
    'mosquitto_passwd -b -c /mqtt-auth/passwd "$MQTT_USERNAME" "$MQTT_PASSWORD"' \
    'python -c "import os,pathlib; n=os.environ[\"MQTT_USERNAME\"]; t=pathlib.Path(\"/templates/acl\").read_text(encoding=\"utf-8\"); pathlib.Path(\"/mqtt-auth/acl\").write_text(t.replace(\"__MQTT_USERNAME__\",n),encoding=\"utf-8\")"' \
    'chown 1883:1883 /mqtt-auth/passwd /mqtt-auth/acl' \
    'chmod 600 /mqtt-auth/passwd /mqtt-auth/acl' \
    > /usr/local/bin/init-mqtt-auth \
    && chmod 755 /usr/local/bin/init-mqtt-auth

RUN mkdir -p /data /config \
    && cp server/config.yaml /config/server.yaml \
    && useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin greenhouse \
    && chown -R greenhouse:greenhouse /data /config

USER greenhouse
EXPOSE 8080
CMD ["python", "-m", "uvicorn", "server.app:app", "--host", "0.0.0.0", "--port", "8080"]


# web 目标：同一 Dockerfile 构建精简 nginx 静态站，避免额外 Dockerfile。
FROM nginx:1.27-alpine AS web
COPY index.html styles.css app.js manifest.webmanifest sw.js /usr/share/nginx/html/
COPY assets/ /usr/share/nginx/html/assets/
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
