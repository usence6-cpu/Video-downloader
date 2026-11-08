# AmmySave - Universal Social Media Video Downloader

A modern, fast, and responsive web application to download videos from **TikTok, YouTube, Facebook, and Instagram** in high-quality formats (1080p, 720p, 480p, and MP3 audio) without watermarks.

---

## 🌟 Features

1. **Modern Clean Interface**: Responsive Glassmorphic Dark UI powered by Tailwind CSS and Lucide Icons.
2. **Multi-Platform Support**:
   - **YouTube**: Standard videos, Shorts, 1080p Full HD, 4K, and audio extraction.
   - **TikTok**: HD video extraction without watermarks.
   - **Instagram**: Reels, posts, and IGTV videos.
   - **Facebook**: Public watch videos and feed clips.
3. **One-Click Paste**: Quick clipboard paste button for easy link insertion.
4. **Format & Resolution Selector**:
   - **Video**: 1080p Full HD, 720p HD, 480p SD, 360p (MP4).
   - **Audio**: 320 kbps High Quality, 128 kbps Standard (MP3).
5. **Fast Backend**: Python FastAPI + `yt-dlp` + `static-ffmpeg` + Deno JS challenge deciphering.
6. **Instant Preview**: Video thumbnail, title, duration, author, and platform badges.
7. **Cloud Anti-Bot Bypass**: Built-in PO-Token support and one-click cookie configuration for cloud hosting environments (such as Railway or Render).

---

## 📁 Project Structure

```
video-downloader/
├── main.py              # FastAPI server (Info extraction, download streaming, web UI)
├── Dockerfile           # Docker container configuration with Deno and ffmpeg
├── requirements.txt     # Python dependencies (fastapi, uvicorn, yt-dlp, curl-cffi, static-ffmpeg)
├── index.html           # Standalone frontend template (Tailwind CSS)
├── app.js               # Frontend JavaScript logic
├── .gitignore           # Ignores temp downloads and Python caches
├── render.yaml          # Render.com deployment blueprint
├── run.bat              # Windows 1-click launch script
└── README.md
```

---

## 🚀 Running Locally (Windows)

1. Double-click the **`run.bat`** file in this directory.
2. It will install dependencies and automatically open `http://localhost:8000` in your browser.

Or run manually via terminal:
```bash
pip install -r requirements.txt
uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

---

## 🐙 Deployment (Railway / Render / Docker)

### Option 1: Railway (Recommended)
1. Push this repository to GitHub.
2. Create a new service on [Railway](https://railway.app) from your GitHub repository.
3. Railway will automatically build using the included `Dockerfile` (installing ffmpeg, Deno, and background PO-Token services).

### Option 2: Render.com
1. Connect your repository on [Render](https://render.com).
2. Use the included `render.yaml` or create a Web Service with:
   - **Build Command**: `pip install -r requirements.txt`
   - **Start Command**: `uvicorn main:app --host 0.0.0.0 --port $PORT`
