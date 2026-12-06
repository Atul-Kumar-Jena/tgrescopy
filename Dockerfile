FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tgvault ./tgvault
RUN useradd --create-home --uid 10001 app \
 && mkdir -p /app/data /app/downloads \
 && chown -R app:app /app
USER app

VOLUME ["/app/data", "/app/downloads"]
CMD ["python", "-m", "tgvault"]
