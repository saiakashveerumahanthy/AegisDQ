FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git curl && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 10001 aegis && mkdir /data && chown aegis /data
WORKDIR /app
COPY requirements.lock.txt .
RUN pip install --no-cache-dir -r requirements.lock.txt
COPY aegis aegis
COPY dbt_project dbt_project
COPY soda soda
COPY docker/dagster /dagster_home
RUN chown -R aegis /dagster_home
ENV AEGIS_HOME=/data DAGSTER_HOME=/dagster_home PYTHONPATH=/app PYTHONUNBUFFERED=1 DO_NOT_TRACK=1 \
    SODA_CORE_TELEMETRY_ENABLED=false DBT_SEND_ANONYMOUS_USAGE_STATS=false
USER aegis
VOLUME /data
