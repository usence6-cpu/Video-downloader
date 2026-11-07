# Use official lightweight Python image
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

# Install system dependencies (ffmpeg is essential for yt-dlp merging 1080p & converting MP3)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Copy all repository files into container
COPY . /app

# Install Python dependencies (auto-detects from root or backend/ folder)
RUN pip install --no-cache-dir --upgrade pip && \
    if [ -f "requirements.txt" ]; then pip install --no-cache-dir -r requirements.txt; \
    elif [ -f "backend/requirements.txt" ]; then pip install --no-cache-dir -r backend/requirements.txt; \
    else pip install --no-cache-dir fastapi uvicorn "yt-dlp[default,curl-cffi]" curl-cffi static-ffmpeg; fi

# Expose default port
EXPOSE 8000

# Start FastAPI server (auto-detects if main.py is in root or backend/)
CMD ["sh", "-c", "if [ -f main.py ]; then uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}; else uvicorn backend.main:app --host 0.0.0.0 --port ${PORT:-8000}; fi"]
