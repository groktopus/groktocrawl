FROM python:3.13-slim

# Playwright's bundled Node needs libatomic before its install commands can run.
RUN apt-get update \
    && apt-get install -y --no-install-recommends iptables passwd libatomic1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright
COPY browser-svc/pyproject.toml .
RUN pip install --no-cache-dir -e .
ARG BUILDARCH
ARG TARGETARCH
# Avoid the bundled Node JIT during Playwright installation on emulated ARM64.
RUN if [ "$TARGETARCH" = arm64 ] && [ "$BUILDARCH" != "$TARGETARCH" ]; then \
        export NODE_OPTIONS=--jitless; \
    fi \
    && python -m playwright install chromium \
    && python -m playwright install-deps chromium
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin browser \
    && chown -R 10001:10001 /ms-playwright

COPY browser-svc/browser_svc/ browser_svc/
COPY common/ common/

EXPOSE 8012
CMD ["uvicorn", "browser_svc.controller:app", "--host", "0.0.0.0", "--port", "8012"]
