# ORBIT (hosted sandbox) on Python 3.11. Build:  docker build -t orbit .   Run:  docker run -p 8000:8000 -e ORBIT_ALLOWED_ORIGINS=http://127.0.0.1:8000 orbit
# No credentials are needed or read. State lives in /data (a private folder); every sandbox in it expires after a few minutes.
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 ORBIT_BASE_DIR=/data/orbit
RUN useradd --system --create-home --uid 1000 orbit && mkdir -p /data && chown orbit:orbit /data
WORKDIR /app
COPY requirements-app.txt .
RUN pip install -r requirements-app.txt
COPY bones ./bones
COPY apps/__init__.py ./apps/__init__.py
COPY apps/orbit ./apps/orbit
COPY docs/scorecard.json docs/mutants.json docs/skeleton.json docs/CONTRACT.md ./docs/
USER orbit
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:%s/health' % os.environ.get('PORT','8000'),timeout=3)"
CMD ["sh", "-c", "exec python -m uvicorn apps.orbit.server:make_app --factory --host 0.0.0.0 --port ${PORT:-8000} --no-server-header"]
