FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
# Keep the database on a mounted volume so orders survive restarts
# (or set DATABASE_URL to an online Postgres database)
ENV DB_PATH=/data/bot.db
VOLUME /data
CMD ["python", "bot.py"]
