FROM python:3.13-slim

# BUDGET_SECURE_COOKIE: the app marks cookies HTTPS-only by itself when it sees HTTPS
# (directly, or via X-Forwarded-Proto from a proxy/tunnel); set 1 to force it.
# FORWARDED_ALLOW_IPS: which proxy addresses may set X-Forwarded-* headers. Default is only
# 127.0.0.1, so a forged X-Forwarded-For from anyone else is ignored. Behind Caddy or a
# tunnel on another container/host, set it to that proxy's address (see README).
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    BUDGET_DATA_DIR=/data \
    FORWARDED_ALLOW_IPS=127.0.0.1

WORKDIR /srv
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && useradd --system --uid 10001 budget \
 && mkdir /data && chown budget /data && chmod 700 /data

COPY app ./app
# demo.py and debug.py are small and have no extra dependencies. offsite_backup.py is left out
# on purpose: it needs `age` and `rclone`, so it runs on the host against the data volume.
COPY tools/manage.py tools/backup.py tools/demo.py tools/debug.py ./tools/

USER budget
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --start-period=20s --start-interval=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
