FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PORT=8080 BOT_DB_PATH=/data/bot.db
WORKDIR /app

COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt "aiohttp>=3.12,<4" \
    && mkdir -p /data && chown 10001:10001 /data

COPY *.py ./
USER 10001:10001
EXPOSE 8080
CMD ["python", "ghaymah_web.py"]
