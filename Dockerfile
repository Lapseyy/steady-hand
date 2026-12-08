# Playwright's image ships Chromium and its system libraries.
# The tag must match the playwright version in requirements.txt.
FROM mcr.microsoft.com/playwright/python:v1.63.0-noble

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV PYTHONPATH=/app \
    STEADYHAND_DB=/data/steadyhand.db \
    STEADYHAND_TRANSCRIPTS=/data/transcripts \
    PYTHONUNBUFFERED=1
RUN useradd -m steady && mkdir -p /data && chown steady /data
USER steady
