FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    DB_PATH=/data/weather.db \
    PORT=8080

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app
COPY static ./static
COPY launcher.py ./

VOLUME ["/data"]
EXPOSE 8080 50222/udp

HEALTHCHECK --interval=60s --timeout=5s --start-period=30s \
  CMD python -c "import os,urllib.request;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8080\")}/healthz',timeout=4)" || exit 1

# launcher.py fetches the newest code from GitHub (if AUTO_UPDATE is on), then starts uvicorn.
CMD ["python", "/app/launcher.py"]
