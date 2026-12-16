FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b AS base
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY intelligence /app/intelligence
COPY tests /app/tests
RUN mkdir -p /var/lib/bakata-intelligence && chown 65532:65532 /var/lib/bakata-intelligence && chmod 0700 /var/lib/bakata-intelligence
USER 65532:65532
CMD ["python", "-m", "intelligence"]

# CI/test-only stage for the `fixture` service: provisions the hash-locked
# `cryptography` wheel set the reader-PKI window tests require. The default
# (runtime) stage and the scheduler never inherit this layer.
FROM base AS fixture-ci
USER root
COPY ci-test-requirements.lock /tmp/ci-test-requirements.lock
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes --no-deps --only-binary=:all: -r /tmp/ci-test-requirements.lock && rm /tmp/ci-test-requirements.lock
USER 65532:65532

# Default build target (scheduler and plain builds): unchanged runtime image.
FROM base AS runtime
