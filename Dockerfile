# Stage 1: the pages' scripts (ui/src TypeScript -> ui/dist), so the host needs no Node.js
FROM node:22-slim AS ui
WORKDIR /app
COPY package.json package-lock.json tsconfig.json ./
RUN npm ci --ignore-scripts && npx --no-install esbuild --version >/dev/null
COPY ui/src ui/src
COPY ui/build.mjs ui/
# Minified, named by content, with Brotli and gzip copies, and the manifest the server reads
RUN npm run build

# Stage 2: Python dependencies from uv.lock, then gnfj itself (editable: the app finds ui/ and
# userscripts/ beside src/, so the source layout stays as it is)
FROM python:3.13-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.13.7 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project --python /usr/local/bin/python3
COPY src src
RUN uv sync --frozen --no-dev --python /usr/local/bin/python3

# Stage 3: runtime
FROM python:3.13-slim
WORKDIR /app
# The deploy time and commit (YYYY-MM-DD_hh.mm.ss_<short sha>, UTC), shown on About
ARG GNFJ_VERSION=dev
ENV GNFJ_VERSION=${GNFJ_VERSION}
RUN useradd --create-home --shell /bin/sh appuser
COPY --from=builder /app/.venv .venv
COPY --from=builder /app/src src
COPY ui/static ui/static
COPY --from=ui /app/ui/dist ui/dist
COPY userscripts userscripts
COPY config.toml config.toml
# Readable whatever the checkout's permissions (a NAS share may leave files owner-only, and the
# app runs as appuser: Python would see gnfj/ but not its modules)
RUN chmod -R a+rX /app/src /app/ui /app/userscripts /app/config.toml && chown appuser /app
ENV PATH=/app/.venv/bin:$PATH
# The app's database must be given (GNFJ_APP_DATABASE_URL): never a SQLite file in the image
ENV GNFJ_REQUIRE_APP_DATABASE_URL=1
USER appuser
EXPOSE 8000
# config.toml (sources and searches, no secrets) is the committed one; secrets come from the
# environment.
# The web UI by default; `gnfj fetch` and `gnfj score` run in the same container.
CMD ["gnfj", "serve", "--host", "0.0.0.0", "--port", "8000"]
