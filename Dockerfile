# Python 3.14 to match wafer; never a 3.14 patch below 3.14.5 (3.14.0-3.14.4
# shipped the incremental GC that 3.14.5 reverted). .python-version sets the
# same minor for CI and local venvs.
FROM python:3.14.11-slim-bookworm@sha256:b295aff0442bf828c71e01c8e6f4eab2076635fd84acc31099132efda6baffb7

ARG TARGETARCH
ARG CHROME_VERSION=159.0.8154.59
ARG CHROME_SHA256=90a50ae501264dcba9ebacf3986475a8ca4fc42c455d06e431da85bea4cca423

WORKDIR /app

# Install curl for healthcheck, gosu for privilege dropping, tini for signal
# forwarding/reaping, and an X server plus a small window manager for wafer's
# headful browser solver.  Chrome's headful window needs a window manager in
# addition to Xvfb; otherwise its window metrics expose the virtual display.
RUN apt-get update && apt-get install -y \
    curl \
    gosu \
    jwm \
    tini \
    unzip \
    x11-utils \
    xvfb \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd -g 100 -o appuser \
    && useradd -r -s /bin/false -u 99 -g appuser appuser

# Install uv for fast package management
RUN pip install --no-cache-dir uv==0.11.29

# Copy project files and lockfile
COPY pyproject.toml uv.lock ./
COPY src/ ./src/

# Image-bundled, pinned reCAPTCHA ONNX assets live outside the mutable
# /app/data volume. Runtime is offline so a customer request can never trigger
# an unbounded model download.
ENV HF_HOME=/app/model-cache

# Install from the lockfile, browser runtime libraries, and the exact official
# Chrome-for-Testing build of the Chrome version wafer's plain client claims.
#
# A session that solves anything in the browser takes on the browser's own
# version, so the browser and the plain client must name the same Chrome.
# wreq's newest TLS profile is 154; wafer claims current stable over it (159
# since wafer 0.8.0), because eBay's Akamai refused Linux clients claiming 154
# where it served ones claiming 157 with identical TLS and HTTP/2 (alternating
# runs, 2026-11-03).
# With this image's browser on 154, every cold eBay search failed fetch's 10 s
# default (0 of 6); on 157, 5 of 6 passed in 5-8 s. Later that day eBay's
# verdict moved for both versions, so the version is one input to it, not all
# of it. Move this pin with the version wafer claims.
#
# Using Patchright's moving ``chrome`` channel would silently upgrade the
# browser past that version and split one protected session across different
# browser identities. Chrome-for-Testing is an official Google build with
# immutable versioned archives. This build verifies the exact four-part version;
# BrowserSolver validates branded Chrome and warns on a version mismatch. Google
# publishes no Linux arm64 build, so fail that architecture explicitly;
# docker-compose.local.yml requests amd64 for Apple Silicon hosts.
RUN if [ "$TARGETARCH" != "amd64" ]; then \
      echo "fetchaller's browser-complete image requires linux/amd64" >&2; \
      exit 1; \
    fi \
    && uv sync --frozen --no-dev --no-editable \
    && uv run python -m patchright install-deps chromium \
    && curl --fail --location --retry 3 \
      --output /tmp/chrome-for-testing.zip \
      "https://storage.googleapis.com/chrome-for-testing-public/${CHROME_VERSION}/linux64/chrome-linux64.zip" \
    && printf '%s  %s\n' "$CHROME_SHA256" /tmp/chrome-for-testing.zip \
      | sha256sum -c - \
    && rm -rf /opt/google/chrome \
    && unzip -q /tmp/chrome-for-testing.zip -d /opt/google \
    && mv /opt/google/chrome-linux64 /opt/google/chrome \
    && rm -f /tmp/chrome-for-testing.zip \
    && chown -R root:root /opt/google/chrome \
    && chmod 4755 /opt/google/chrome/chrome_sandbox \
    && ACTUAL_CHROME_VERSION=$(/opt/google/chrome/chrome --version) \
    && echo "Pinned browser: ${ACTUAL_CHROME_VERSION}" \
    && test "$(printf '%s\n' "$ACTUAL_CHROME_VERSION" | awk '{print $NF}')" = \
      "$CHROME_VERSION" \
    && HF_HUB_OFFLINE=0 uv run python -c "from huggingface_hub import snapshot_download; snapshot_download('Averyyyyyy/wafer-models', revision='ee0a26676466f7c6845d75ea7f6ea46a4306bbba', allow_patterns=['wafer_cls_s.onnx', 'wafer_det_s.onnx'])" \
    && printf '%s  %s\n%s  %s\n' \
        '7a012f058e0c64160aaa9511923da66c65ca424579f18fc96a483f8638dccc65' "$HF_HOME/hub/models--Averyyyyyy--wafer-models/snapshots/ee0a26676466f7c6845d75ea7f6ea46a4306bbba/wafer_cls_s.onnx" \
        '6b27ce390befa8afa7de37416084ea79b87d101635d3783f04f5308191da001b' "$HF_HOME/hub/models--Averyyyyyy--wafer-models/snapshots/ee0a26676466f7c6845d75ea7f6ea46a4306bbba/wafer_det_s.onnx" \
        | sha256sum -c -

# Add venv to PATH so python/fetchaller-mcp use the installed packages
ENV PATH="/app/.venv/bin:$PATH"

# Create data directory for persistent state
RUN mkdir -p /app/data

# Keep code, browser assets, and model artifacts immutable to the service
# user. Only /app/data is mutable and is chowned again by entrypoint.sh for a
# caller-provided PUID/PGID.
RUN chown -R root:root /app \
    && chown -R appuser:appuser /app/data \
    && chmod -R a-w /app/model-cache

# Entrypoint fixes volume permissions then drops to appuser
COPY entrypoint.sh /entrypoint.sh
COPY healthcheck.sh /healthcheck.sh
RUN chmod +x /entrypoint.sh /healthcheck.sh
ENTRYPOINT ["/usr/bin/tini", "--", "/entrypoint.sh"]

# Environment variables with defaults
ENV HTTP_PORT=6000
ENV HTTP_STARTUP_TIMEOUT=180
ENV APP_SHUTDOWN_TIMEOUT=60
ENV RATE_LIMIT_REQUESTS=100
# Virtual display for the headful browser solver. Declared here (not exported by
# entrypoint.sh) so `docker exec` sessions see the same value the server uses;
# entrypoint.sh starts the Xvfb instance that serves it.
ENV DISPLAY=:99
ENV BROWSER_PREFLIGHT=1
ENV BROWSER_EXECUTABLE_PATH=/opt/google/chrome/chrome
# Chrome-for-Testing still initializes Crashpad and fontconfig when its
# per-context profile is temporary. appuser intentionally has no writable home,
# so give those process-level caches explicit ephemeral locations.
ENV XDG_CONFIG_HOME=/tmp/fetchaller-xdg/config
ENV XDG_CACHE_HOME=/tmp/fetchaller-xdg/cache
ENV DATA_DIR=/app/data
# Cookie cache must go in the mounted volume, not $HOME. appuser has no home
# directory in this image, so wafer's home-directory default is not durable.
# /app/data is chowned to appuser by entrypoint.sh.
ENV WAFER_CACHE_DIR=/app/data/wafer
ENV HF_HUB_OFFLINE=1

LABEL io.modelcontextprotocol.server.name="io.github.Averyy/fetchaller-mcp"

# Default port; override with HTTP_PORT env var
EXPOSE 6000

# Healthcheck (uses shell form for variable expansion)
HEALTHCHECK --interval=30s --timeout=5s --start-period=90s --retries=3 \
    CMD ["/healthcheck.sh"]

# Run in HTTP mode
CMD ["python", "-m", "fetchaller.main", "--http"]
