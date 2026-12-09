FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && useradd --system --uid 10001 auction && mkdir /data && chown auction /data
COPY --chmod=0644 app.py index.html app.js style.css admin-login.html admin-login.js admin-qr.js ./
COPY --chmod=0644 assets/* ./assets/
RUN chmod 0755 /app/assets
USER auction
ENV DATA_DIR=/data REQUIRE_PERSISTENT_DATA=1
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "from urllib.request import urlopen; urlopen('http://127.0.0.1:8000/api/trees', timeout=3).close()"]
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1", "--timeout-graceful-shutdown", "5", "--no-access-log"]
