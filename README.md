# OmniSave - Universal Social Media Video Downloader

Ek modern, clean aur fast website jahan se users **TikTok, YouTube, Facebook, aur Instagram** ki videos high-quality formats (1080p, 720p, 480p, MP3 Audio) mein download kar sakte hain.

---

## 🌟 Features

1. **Simple & Clean Interface**: Modern Glassmorphic Dark UI (Tailwind CSS + Lucide Icons).
2. **Multi-Platform Support**:
   - YouTube (Videos & Shorts)
   - TikTok (Watermark ke baghair + Anti-Bot Impersonation)
   - Instagram (Reels & Videos)
   - Facebook (Watch & Feed Videos)
3. **One-Click Paste**: Direct clipboard se video link paste karne ka button.
4. **Format & Resolution Selector**:
   - **Video**: 1080p Full HD, 720p HD, 480p SD, 360p (MP4)
   - **Audio**: 320 kbps High Quality, 128 kbps Standard (MP3)
5. **Fast Backend**: Python FastAPI + `yt-dlp` + `static-ffmpeg` (auto stream & download).
6. **Instant Preview**: Video thumbnail, duration, author aur platform badge.

---

## 📁 Project Structure

```
video-downloader/
├── backend/
│   ├── main.py              # FastAPI Server (Extract info & stream downloads)
│   └── requirements.txt     # Python dependencies (fastapi, uvicorn, yt-dlp, curl-cffi, static-ffmpeg)
├── frontend/
│   ├── index.html           # Modern responsive web app (Tailwind CSS)
│   └── app.js               # Frontend JavaScript logic (Fetch, Preview, Download)
├── .gitignore               # Ignores temp files, cache, and virtualenvs
├── render.yaml              # Render.com 1-Click Blueprint Configuration
├── run.bat                  # Windows 1-Click Launch Script
└── README.md
```

---

## 🚀 Local Run Karne Ka Tareeqa (Windows)

### Option 1: 1-Click Script
1. Folder open karein: `C:\Users\usenc\.gemini\antigravity\scratch\video-downloader\`
2. **`run.bat`** file par double click karein.
3. Automatically browser mein `http://localhost:8000` open ho jayega.

---

## 🐙 GitHub Par Upload Karne Ka Tareeqa

PowerShell ya CMD open karke yeh commands run karein:

```powershell
cd C:\Users\usenc\.gemini\antigravity\scratch\video-downloader

# Git repository initialize karein
git init
git add .
git commit -m "Initial commit - OmniSave Video Downloader"

# GitHub par new repo create karke link karein (apna repo URL paste karein):
git branch -M main
git remote add origin https://github.com/YOUR_USERNAME/omnisave-video-downloader.git
git push -u origin main
```

---

## ☁️ Render.com Par 1-Click Free Deployment

Aapke project mein **`render.yaml`** tayyar hai. Is se Render automatically sab kuch configure kar leta hai:

1. [Render.com](https://render.com) par free account banayein ya login karein.
2. Dashboard par ja kar **"New +"** button click karein aur **"Blueprint"** select karein.
3. Apna GitHub repository connect karein.
4. Render automatically `render.yaml` ko detect kar lega aur service setup kar dega:
   - **Runtime**: Python 3.11
   - **Plan**: Free
   - **Build**: `pip install -r backend/requirements.txt`
   - **Start**: `python -m uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
5. **"Apply"** button click karein!
6. Kuch lamhon mein aapki website live ho jayegi aur aapko free HTTPS link mil jayega (e.g., `https://omnisave-video-downloader.onrender.com`).
