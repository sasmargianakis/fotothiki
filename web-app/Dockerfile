FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
WORKDIR /app
COPY web-app/requirements.txt .
# Debian fixes newer than the base image. pip goes too: the app never uses it, and its bundled
# copies of other packages carry advisories of their own.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
  && pip install --require-hashes --only-binary=:all: --no-cache-dir -r requirements.txt \
  && pip uninstall -y pip && rm -rf /usr/local/lib/python3.13/ensurepip && mkdir /data && chown 10001:10001 /data
COPY src/fotothiki/core /app/src/fotothiki/core
COPY src/fotothiki/data /app/src/fotothiki/data
COPY src/fotothiki/__init__.py /app/src/fotothiki/
COPY mobile/app/android/app/src/main/python/phone_viewer.py mobile/app/android/app/src/main/python/phone_tags.py mobile/app/android/app/src/main/python/phone_editor.py /app/
COPY web-app/*.py /app/
COPY web-app/static /app/static
ENV PYTHONPATH=/app/src DATA_DIR=/data OPENBLAS_NUM_THREADS=1
USER 10001:10001
EXPOSE 8080
HEALTHCHECK CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/healthz',timeout=3)"
CMD ["python","serve.py"]
