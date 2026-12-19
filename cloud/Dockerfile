FROM python:3.12-slim-bookworm
RUN groupadd -g 10001 autogpu && useradd -r -m -u 10001 -g autogpu autogpu
WORKDIR /app
COPY LICENSE ./
COPY cloud/__init__.py cloud/agents.py cloud/control.py cloud/demo.py cloud/gateway.py cloud/server.py cloud/
COPY cloud/static/ cloud/static/
COPY dist/agent-linux-amd64.tar.gz dist/
USER autogpu
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
CMD ["python3", "-m", "cloud.server"]
