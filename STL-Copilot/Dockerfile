FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends libstdc++6 tini \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
RUN printf '#!/bin/sh\ncd /srv && exec python -m app.verwaltung "$@"\n' > /usr/local/bin/verwaltung \
    && chmod 755 /usr/local/bin/verwaltung
RUN python -m compileall -q app && mkdir -p /data /bibliotheken && chown 1000:1000 /data
ENV DATA_DIR=/data LIBRARY_ROOT=/bibliotheken PYTHONUNBUFFERED=1 OPENBLAS_NUM_THREADS=2
USER 1000:1000
EXPOSE 8080
VOLUME /data
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8080/api/v1/status', timeout=4)"]
ENTRYPOINT ["tini", "--"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port 8080 --proxy-headers --forwarded-allow-ips \"${TRUSTED_PROXY:-127.0.0.1}\""]
