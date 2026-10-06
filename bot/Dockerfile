FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY *.py .

ENV MPLCONFIGDIR=/tmp/matplotlib \
    FUEL_DB_PATH=/app/data/fuel.db

CMD ["python", "-u", "fuel_bot.py"]
