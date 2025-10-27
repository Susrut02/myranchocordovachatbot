# ~/project-ai-assistant/Dockerfile
FROM python:3.11-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD exec uvicorn http_server:app --host 0.0.0.0 --port ${PORT:-8080} --log-level info
