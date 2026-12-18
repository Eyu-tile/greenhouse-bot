FROM python:3.13-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Keep the database on a mounted volume so orders survive restarts
# (or set TURSO_DATABASE_URL / DATABASE_URL to an online database)
ENV DB_PATH=/data/bot.db PYTHONUNBUFFERED=1
# run as a normal user, not root; it may write the database, menu snapshot and dish cards
RUN useradd --create-home --uid 10001 bot && mkdir -p /data && chown -R bot:bot /app /data
USER bot
VOLUME /data
# webhook mode answers /health (503 when the database is unreachable); polling mode has no web server
HEALTHCHECK --interval=60s --timeout=5s --start-period=30s --retries=3 CMD \
  [ -z "$WEBHOOK_URL$RENDER_EXTERNAL_URL" ] || python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/health' % os.getenv('PORT', '10000'), timeout=4)"
CMD ["python", "bot.py"]
