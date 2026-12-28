FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS python-base

# Backport GHSA-rr9w-vmjp-9cg9 from python-pillow/Pillow@f1d7ae17507a9131ee5f7599dd045a6ef4d40e08.
# Build just the affected extension against the exact release used by the web wheel.
FROM python-base AS pillow-fix
RUN apt-get update && apt-get install -y --no-install-recommends gcc libc6-dev patch
WORKDIR /build
ADD --checksum=sha256:cdcd1ba258178f7356d74170c9a81ba4eab6a5d55748bc402a5a2a6fe6be3510 https://files.pythonhosted.org/packages/ce/a4/9cc30690a394a8305e8be4c9036aa16d0dfddadd09079860b582f562496d/pillow-13.0.0.tar.gz pillow.tar.gz
COPY web-app/pillow-imagemath.patch .
RUN tar -xzf pillow.tar.gz --strip-components=1 \
 && patch --fuzz=0 -p1 < pillow-imagemath.patch \
 && gcc -O2 -fPIC -shared $(python3-config --includes) src/_imagingmath.c -lm -o "_imagingmath$(python3-config --extension-suffix)"

FROM python-base
WORKDIR /app
COPY web-app/requirements.txt .
# Debian fixes newer than the base image. pip goes too: the app never uses it, and its bundled
# copies of other packages carry advisories of their own.
RUN apt-get update && apt-get upgrade -y && rm -rf /var/lib/apt/lists/* \
  && pip install --require-hashes --only-binary=:all: --no-cache-dir -r requirements.txt \
  && pip uninstall -y pip && rm -rf /usr/local/lib/python3.13/ensurepip && mkdir /data && chown 10001:10001 /data
COPY --from=pillow-fix /build/_imagingmath*.so /usr/local/lib/python3.13/site-packages/PIL/
RUN python - <<'PYTHON'
import PIL
from PIL import Image, ImageMath

if PIL.__version__ != "13.0.0":
    raise RuntimeError("Review or remove the Pillow 13.0.0 backport before upgrading")
a = Image.new("I", (1, 1), -(2**31))
b = Image.new("I", (1, 1), -1)
assert ImageMath.lambda_eval(lambda x: x["a"] / x["b"], a=a, b=b).getpixel((0, 0)) == -(2**31)
assert ImageMath.lambda_eval(lambda x: x["a"] % x["b"], a=a, b=b).getpixel((0, 0)) == 0
PYTHON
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
