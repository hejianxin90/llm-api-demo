FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

ENV PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus_multiproc

RUN chmod +x /app/docker-entrypoint.sh

EXPOSE 8000

ENTRYPOINT ["/app/docker-entrypoint.sh"]

CMD [ "gunicorn","-c", "gunicorn.conf.py","-k", "uvicorn_worker.UvicornWorker","-w", "4","-b", "0.0.0.0:8000","api:app"]
