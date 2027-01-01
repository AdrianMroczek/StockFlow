FROM python:3.13-slim AS builder
WORKDIR /app

COPY requirements.txt .
RUN pip install --user --no-cache-dir -r requirements.txt

FROM python:3.13-slim
WORKDIR /app

RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data /app/.nicegui
COPY --from=builder /root/.local /home/appuser/.local
COPY --chown=appuser:appuser app ./app

RUN chown -R appuser:appuser /app/data /app/.nicegui

ENV PATH=/home/appuser/.local/bin:$PATH \
    PYTHONPATH=/app/app \
    NICEGUI_STORAGE_PATH=/app/.nicegui \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

USER appuser
EXPOSE 8005

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8005/', timeout=3)" || exit 1

CMD ["python", "app/main.py"]
