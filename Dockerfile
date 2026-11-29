FROM python:3.14-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    SALES_DIR=/data

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt ./
RUN --mount=type=secret,id=pip_ca \
    if [ -f /run/secrets/pip_ca ]; then \
        cat /etc/ssl/certs/ca-certificates.crt /run/secrets/pip_ca > /tmp/pip-ca.pem \
        && export PIP_CERT=/tmp/pip-ca.pem; \
    fi \
    && python -m pip install --no-cache-dir --disable-pip-version-check -r requirements.txt \
    && rm -f /tmp/pip-ca.pem \
    && install -d -o 10001 -g 10001 /data

COPY imdtravel/ ./imdtravel/

USER 10001:10001
EXPOSE 8080

CMD ["python", "-m", "uvicorn", "imdtravel.main:app", "--host", "0.0.0.0", "--port", "8080", "--no-access-log", "--log-config", "imdtravel/log_config.json"]
