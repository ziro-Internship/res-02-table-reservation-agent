# Day 16: Production-ready container image for RES-02 Table Reservation Agent
FROM python:3.12-slim

WORKDIR /app

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# Install PostgreSQL runtime client library for psycopg
RUN apt-get update \
    && apt-get install -y --no-install-recommends libpq5 \
    && rm -rf /var/lib/apt/lists/*

# Install Python dependencies before copying application source for layer caching
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Create dedicated non-root user
RUN addgroup --system appuser && adduser --system --ingroup appuser appuser

# Copy runtime application, configuration, synthetic datasets, and knowledge base
COPY --chown=appuser:appuser app ./app
COPY --chown=appuser:appuser config ./config
COPY --chown=appuser:appuser data ./data
COPY --chown=appuser:appuser knowledge ./knowledge

USER appuser

EXPOSE 8000

CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
