# Two images: "api" runs Django, in production and for local work. "checks" holds the code
# checking tools and is only used locally, by docker-compose.yml.
# Build from the backend folder: docker build -t halalify-api .
# Alpine is the smallest Linux that Python's official images offer.
FROM python:3.13-alpine AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install packages before copying the code, so that code changes reuse this layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check

# Run as an ordinary user, so a break-in would not have full control of the container.
RUN adduser -D -u 1000 app


FROM base AS checks

# The type check uses git to find changed lines. Git refuses to read a folder that belongs
# to another user, which a shared folder can look like, so /project is marked as safe.
RUN apk add --no-cache git && git config --system --add safe.directory /project

COPY requirements-dev.txt .
RUN pip install --no-cache-dir -r requirements-dev.txt && pip check

USER app


# Keep this one last: a plain "docker build", as in CI and on Railway, builds the last image.
FROM base AS api

# The import_off_products command uses curl to download the product data.
RUN apk add --no-cache curl

COPY . .
USER app

# Railway sets PORT. "exec" lets the server receive stop signals and shut down cleanly.
CMD ["sh", "-c", "exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000}"]
