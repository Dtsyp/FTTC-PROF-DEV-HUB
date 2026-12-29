# Server image: the React client is built in a separate stage and served by FastAPI.
FROM node:24.22.3-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# The client imports shared dictionaries (achievement types, catalog synonyms) from app/*.json.
COPY app/*.json ../app/
# vite writes the cabinet to ../app/static/catalogs
RUN npm run build

FROM python:3.13.18-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /srv
COPY requirements.txt ./
RUN pip install -r requirements.txt
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
COPY --from=frontend /src/app/static/catalogs ./app/static/catalogs
COPY deploy/app ./deploy
RUN useradd --system --uid 10001 --no-create-home fttc
USER fttc
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=6 CMD ["python", "deploy/healthcheck.py"]
# Production mode: staff password login (and ITMO ID once configured) behind Caddy on FTTC_PUBLIC_ORIGIN.
CMD ["sh", "deploy/start.sh"]
