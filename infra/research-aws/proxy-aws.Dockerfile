# AWS fixture proxy runtime. The separate offline proxy.Dockerfile stays free
# of SDK dependencies for the disposable local mTLS laboratory.
FROM python:3.12-slim@sha256:191083cdf6c7bda8c76158983163ead5d5cf7b77cf3033e805bb0f5296f51b4b
WORKDIR /opt/bakata
COPY infra/research-aws/coordinator-requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir --disable-pip-version-check --require-hashes --no-deps --only-binary=:all: -r /tmp/requirements.lock \
    && rm /tmp/requirements.lock \
    && mkdir -p /run/bakata-proxy-pki \
    && chown 65534:65534 /run/bakata-proxy-pki \
    && chmod 0700 /run/bakata-proxy-pki
COPY services/intelligence/intelligence/ /opt/bakata/intelligence/
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
USER 65534:65534
VOLUME ["/run/bakata-proxy-pki"]
ENTRYPOINT ["python","-m","intelligence.research_proxy_aws_bootstrap"]
