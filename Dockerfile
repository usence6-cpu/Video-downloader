# Use official lightweight Python image
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

# Install system dependencies (ffmpeg for 1080p/MP3, nodejs for YouTube JS challenge deciphering, unzip)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    nodejs \
    ca-certificates \
    curl \
    unzip \
    && rm -rf /var/lib/apt/lists/*

# Install Deno JS runtime (yt-dlp needs Deno >= 2.3 or Node >= 22 to solve YouTube n/sig challenges;
# Debian's apt nodejs is too old and gets ignored -> "Requested format is not available")
RUN curl -fsSL https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip -o /tmp/deno.zip && \
    unzip -q -o /tmp/deno.zip -d /usr/local/bin/ && \
    chmod +x /usr/local/bin/deno && \
    rm -f /tmp/deno.zip && \
    deno --version

# Install bgutil-pot Rust PO-Token server & extract matching yt-dlp plugin for YouTube Datacenter Anti-Bot bypass
RUN curl -sSL https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs/releases/latest/download/bgutil-pot-linux-x86_64 -o /usr/local/bin/bgutil-pot && \
    chmod +x /usr/local/bin/bgutil-pot && \
    mkdir -p /etc/yt-dlp/plugins && \
    curl -sSL https://github.com/jim60105/bgutil-ytdlp-pot-provider-rs/releases/latest/download/bgutil-ytdlp-pot-provider-rs.zip -o /tmp/bgutil-plugin.zip && \
    unzip -q -o /tmp/bgutil-plugin.zip -d /etc/yt-dlp/plugins/ && \
    rm -f /tmp/bgutil-plugin.zip || true

WORKDIR /app

# Copy all repository files into container
COPY . /app

# Install Python dependencies (auto-detects from root or backend/ folder)
RUN pip install --no-cache-dir --upgrade pip && \
    if [ -f "requirements.txt" ]; then pip install --no-cache-dir -r requirements.txt; \
    elif [ -f "backend/requirements.txt" ]; then pip install --no-cache-dir -r backend/requirements.txt; \
    else pip install --no-cache-dir fastapi uvicorn "yt-dlp[default,curl-cffi]" curl-cffi static-ffmpeg; fi && \
    pip install --no-cache-dir --upgrade "yt-dlp[default,curl-cffi]"

EXPOSE 8000

# Start background PO-Token server (port 4416) + FastAPI server
CMD ["sh", "-c", "(if command -v bgutil-pot >/dev/null 2>&1; then bgutil-pot server --host 127.0.0.1 --port 4416 >/dev/null 2>&1 & sleep 1; fi) && if [ -f main.py ]; then uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}; else uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}; fi"]
