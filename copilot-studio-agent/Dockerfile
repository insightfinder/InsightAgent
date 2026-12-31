FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TIKTOKEN_CACHE_DIR=/app/tiktoken \
    COPILOT_STUDIO_AGENT_CONFIG=/etc/copilot-studio-agent/config.yaml

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN python -c "import tiktoken; tiktoken.get_encoding('o200k_base')"

COPY copilot_studio_agent ./copilot_studio_agent

RUN useradd --system --uid 10001 --no-create-home copilot \
    && mkdir -p /data \
    && chown 10001 /data
USER 10001

ENTRYPOINT ["python", "-m", "copilot_studio_agent"]
