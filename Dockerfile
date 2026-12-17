# TwinForge console: a single, dependency-free Python 3.12 image.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Stdlib only: there is nothing to pip install, so the image is just the code.
COPY twinforge/ twinforge/
COPY web/ web/
COPY dashboard/ dashboard/
COPY app.py demo.py evaluate.py requirements.txt ./

# Run as an unprivileged user; results/ holds saved runs and evaluation output.
RUN useradd --create-home --uid 10001 twinforge \
 && mkdir -p results/runs \
 && chown -R twinforge:twinforge /app/results
USER twinforge

EXPOSE 8000

HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/topology', timeout=2)"

CMD ["python", "app.py", "--host", "0.0.0.0", "--port", "8000"]
