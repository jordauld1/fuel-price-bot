FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py .

ENV MPLCONFIGDIR=/tmp/matplotlib \
    FUEL_DB_PATH=/app/data/fuel.db

# The start period covers the first history backfill, before snapshots begin.
HEALTHCHECK --interval=5m --timeout=10s --start-period=15m --retries=3 \
    CMD ["python", "healthcheck.py"]

CMD ["python", "-u", "fuel_bot.py"]
