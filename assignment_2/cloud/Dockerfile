# Cloud Node image - compute back-end (build context: the assignment_2 folder)
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app
COPY cloud/requirements.txt /tmp/requirements.txt
RUN pip install -r /tmp/requirements.txt \
    && useradd --system --uid 10001 --no-create-home --shell /usr/sbin/nologin appuser

COPY common/ /app/common/
COPY cloud/ /app/cloud/

# never run as root inside the container
USER 10001
EXPOSE 6000

HEALTHCHECK --interval=10s --timeout=3s --start-period=30s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:6000/health', timeout=2)"

CMD ["gunicorn", "--workers", "1", "--threads", "4", "--timeout", "900", \
     "--worker-tmp-dir", "/dev/shm", "--bind", "0.0.0.0:6000", \
     "--access-logfile", "-", "cloud.app:create_app()"]
