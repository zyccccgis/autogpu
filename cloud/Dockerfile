FROM python:3.12-slim-bookworm
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client netcat-openbsd \
    && rm -rf /var/lib/apt/lists/*
ARG RELAY_UID=10001
ARG RELAY_GID=10001
RUN groupadd -g "$RELAY_GID" autogpu && useradd -r -m -u "$RELAY_UID" -g autogpu autogpu
WORKDIR /app
COPY LICENSE ./
COPY cloud/__init__.py cloud/agents.py cloud/control.py cloud/demo.py cloud/gateway.py cloud/server.py cloud/
COPY cloud/static/ cloud/static/
COPY node/runtime/remote.py node/runtime/
COPY dist/agent-linux-amd64.tar.gz dist/
USER autogpu
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python3", "-m", "cloud.server"]
