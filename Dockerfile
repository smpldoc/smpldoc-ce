# smpldoc-ce image. The base is pinned by digest; Dependabot proposes updates within Python 3.15 only.
# It is Docker's official Python image, pulled from Amazon ECR Public (public.ecr.aws/docker/library), which
# serves the same images by the same digests as Docker Hub and needs no login. CI asks Docker Hub when it does not
# answer (scripts/build_image.py). No build tools, and one Python
# package, pinned by hash (requirements.txt): the rest of the app is the standard library plus the files in smpldoc/. The build applies Debian's
# security fixes to the packages already there, because the upstream image can lag them.
#
# Two programs read PDFs and images, on this machine with nothing sent out: Poppler takes a PDF's own text
# and renders its pages to images, and Tesseract (English) reads the text in images and scanned pages.
# Python's standard library can do neither. They come from Debian, signed and security-patched, installed
# by name like the security fixes above: an exact version pin would vanish from the mirror at the next
# Debian fix and break the build. The CI SBOM records every version.
FROM public.ecr.aws/docker/library/python:3.15-slim-trixie@sha256:0f67aa500f18586fe4e9bb124c4431661e28e5254fddab76027fc8b8fc751b8a

COPY requirements.txt /tmp/requirements.txt

# Smaller attack surface: nothing here needs pip at run time.
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get upgrade -y --no-install-recommends \
 && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends poppler-utils tesseract-ocr tesseract-ocr-eng \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*.deb \
 && python -m pip install --no-cache-dir --no-compile --require-hashes --no-deps --only-binary :all: -r /tmp/requirements.txt \
 && rm /tmp/requirements.txt \
 && { python -m pip uninstall -y pip setuptools wheel >/dev/null 2>&1 || true; } \
 && groupadd --system --gid 10001 smpldoc \
 && useradd --system --uid 10001 --gid 10001 --no-create-home --shell /usr/sbin/nologin smpldoc \
 && mkdir /data && chown 10001:10001 /data && chmod 700 /data

WORKDIR /app
COPY smpldoc/ /app/smpldoc/

# Inside a container the app must listen on all interfaces so the host can reach it. The portal still
# answers only requests addressed to localhost unless SMPLDOC_PORTAL=public with an https address
# (docs/decisions/0003-portal-access.md). Publish the port on 127.0.0.1 unless you mean otherwise.
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONPATH=/app \
    SMPLDOC_DATA_DIR=/data SMPLDOC_BIND=0.0.0.0 SMPLDOC_PORT=8080

USER 10001:10001
STOPSIGNAL SIGTERM
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import os,sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:'+os.environ.get('SMPLDOC_PORT','8080')+'/healthz', timeout=3).status==200 else 1)"]
ENTRYPOINT ["python", "-m", "smpldoc"]
CMD ["run"]
