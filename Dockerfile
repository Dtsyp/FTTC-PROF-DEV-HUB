# Server image: the React client is built in a separate stage and served by FastAPI.
FROM node:24.22.3-bookworm-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# vite writes the cabinet to ../app/static/catalogs and the demo login to ../app/demo_login_dist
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
COPY --from=frontend /src/app/demo_login_dist ./app/demo_login_dist
RUN useradd --system --uid 10001 --no-create-home fttc
USER fttc
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --retries=6 CMD ["python", "-m", "app.healthcheck"]
# FTTC_SITE_MODE selects pilot or demo (app/site.py); local synthetic login stays disabled outside 127.0.0.1.
# The port is reachable only from the Compose network, so forwarded headers come from Caddy.
CMD ["uvicorn", "app.site:application", "--factory", "--host", "0.0.0.0", "--port", "8000", \
     "--proxy-headers", "--forwarded-allow-ips", "*", "--no-access-log"]
