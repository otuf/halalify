# Image for the Django API, used in production and by docker-compose.yml for local work.
# Build from the backend folder: docker build -t halalify-api .
# Alpine is the smallest Linux that Python's official images offer.
FROM python:3.13-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Install packages before copying the code, so that code changes reuse this layer.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check

COPY . .

# Run as an ordinary user, so a break-in would not have full control of the container.
RUN adduser -D -u 1000 app
USER app

# Railway sets PORT. "exec" lets the server receive stop signals and shut down cleanly.
CMD ["sh", "-c", "exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000}"]
