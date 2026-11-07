import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Query, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, Response
import yt_dlp

# Automatically add static ffmpeg to PATH if installed
try:
    import static_ffmpeg
    static_ffmpeg.add_paths(weak=True)
except Exception:
    pass

app = FastAPI(title="OmniSave Universal Video Downloader API")

# Enable CORS for all web clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

TEMP_DIR = Path(tempfile.gettempdir()) / "omnisave_downloads"
TEMP_DIR.mkdir(parents=True, exist_ok=True)

NO_CACHE_HEADERS = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


def get_base_ydl_opts(use_impersonate: bool = True):
    """Helper to return base yt-dlp options with safe anti-bot impersonation"""
    opts = {
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
    }
    if use_impersonate:
        try:
            from yt_dlp.networking.impersonate import ImpersonateTarget
            opts['impersonate'] = ImpersonateTarget.from_str('chrome')
        except Exception:
            pass
    return opts


def extract_info_with_fallback(url: str, download: bool = False, extra_opts: Optional[dict] = None):
    """
    Attempts extraction with Chrome impersonation first, and falls back to standard
    extraction if impersonation target is unavailable or fails.
    """
    last_error = None
    for use_imp in (True, False):
        ydl_opts = get_base_ydl_opts(use_impersonate=use_imp)
        if not download:
            ydl_opts['skip_download'] = True
        if extra_opts:
            ydl_opts.update(extra_opts)
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=download)
                if info:
                    return info, ydl
        except Exception as e:
            last_error = e
            continue
    raise last_error or Exception("Video could not be extracted.")


def cleanup_file(path: str):
    """Background task to delete temporary download file after serving"""
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception as e:
        print(f"Error cleaning up {path}: {e}")


def format_bytes(bytes_num: Optional[int]) -> str:
    """Helper to convert bytes into human readable size string"""
    if not bytes_num:
        return "Auto size"
    for unit in ['B', 'KB', 'MB', 'GB']:
        if bytes_num < 1024.0:
            return f"{bytes_num:.1f} {unit}"
        bytes_num /= 1024.0
    return f"{bytes_num:.1f} GB"


@app.get("/api/info")
def get_video_info(url: str = Query(..., description="Target video URL")):
    """
    Extracts metadata, thumbnails, and available format resolutions (1080p, 720p, etc.)
    using yt-dlp across TikTok, YouTube, Instagram, Facebook, and more.
    """
    try:
        info, _ = extract_info_with_fallback(url, download=False)

        title = info.get('title', 'Social Video')
        thumbnail = info.get('thumbnail', '')
        duration = info.get('duration', 0)
        uploader = info.get('uploader') or info.get('channel') or info.get('extractor_key', 'Creator')

        formats = info.get('formats', [])
        video_formats = []
        audio_formats = []

        seen_res = set()
        standard_resolutions = [2160, 1440, 1080, 720, 576, 540, 480, 360, 240]

        # Sort formats so direct https mp4 formats with known filesize come before m3u8 streams
        sorted_formats = sorted(
            formats,
            key=lambda x: (
                0 if x.get('protocol') == 'https' and x.get('ext') == 'mp4' else 1,
                0 if (x.get('filesize') or x.get('filesize_approx')) else 1,
            )
        )

        for f in sorted_formats:
            width = f.get('width')
            height = f.get('height')
            vcodec = f.get('vcodec', 'none')
            filesize = f.get('filesize') or f.get('filesize_approx')

            if vcodec == 'none' or not height:
                continue

            # Support both horizontal (1920x1080) and vertical (1080x1920) videos
            res = min(width, height) if width and height else height

            if res in standard_resolutions and res not in seen_res:
                seen_res.add(res)
                display_res = 540 if res == 576 else res
                quality_label = f"{display_res}p"
                if display_res >= 1080:
                    quality_label += " Full HD"
                elif display_res >= 720:
                    quality_label += " HD"
                else:
                    quality_label += " SD"

                video_formats.append({
                    "quality": quality_label,
                    "ext": "MP4",
                    "format_id": f.get('format_id') or str(height),
                    "height": display_res,
                    "size": format_bytes(filesize),
                    "note": "Crisp" if display_res >= 720 else "Fast"
                })

        video_formats.sort(key=lambda x: x.get('height', 0), reverse=True)

        if not video_formats:
            video_formats.append({
                "quality": "HD Best Quality",
                "ext": "MP4",
                "format_id": "best",
                "size": format_bytes(info.get('filesize') or info.get('filesize_approx')),
                "note": "Original Stream"
            })

        audio_formats.append({
            "quality": "High Quality (320 kbps)",
            "ext": "MP3",
            "format_id": "bestaudio/best",
            "size": "~4 MB"
        })
        audio_formats.append({
            "quality": "Standard (128 kbps)",
            "ext": "MP3",
            "format_id": "worstaudio/bestaudio",
            "size": "~2 MB"
        })

        return {
            "title": title,
            "thumbnail": thumbnail,
            "duration": duration,
            "uploader": uploader,
            "extractor": info.get('extractor_key', 'General'),
            "video_formats": video_formats,
            "audio_formats": audio_formats,
        }

    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error extracting video: {str(e) or repr(e)}")


@app.get("/api/download")
def download_video(
    background_tasks: BackgroundTasks,
    url: str = Query(...),
    format_id: str = Query("best"),
    type: str = Query("video", pattern="^(video|audio)$")
):
    """
    Downloads and streams the video or audio file to the user's browser.
    """
    out_template = str(TEMP_DIR / "%(id)s_%(title).50s.%(ext)s")
    extra_opts = {'outtmpl': out_template}

    if type == "audio":
        extra_opts['format'] = 'bestaudio/best'
        extra_opts['postprocessors'] = [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        }]
    else:
        if format_id == "best":
            format_selector = "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best"
        elif format_id.isdigit():
            format_selector = f"{format_id}+bestaudio[ext=m4a]/{format_id}+bestaudio/{format_id}/best"
        else:
            format_selector = f"{format_id}+bestaudio[ext=m4a]/{format_id}+bestaudio/{format_id}/best"

        extra_opts['format'] = format_selector
        extra_opts['merge_output_format'] = 'mp4'

    try:
        info, ydl = extract_info_with_fallback(url, download=True, extra_opts=extra_opts)
        filename = ydl.prepare_filename(info)

        base, _ = os.path.splitext(filename)
        if type == "audio":
            final_file = f"{base}.mp3"
            if not os.path.exists(final_file):
                final_file = filename
            media_type = "audio/mpeg"
            download_name = f"{info.get('title', 'audio')[:40]}.mp3"
        else:
            final_file = f"{base}.mp4"
            if not os.path.exists(final_file):
                final_file = filename
            media_type = "video/mp4"
            download_name = f"{info.get('title', 'video')[:40]}.mp4"

        if not os.path.exists(final_file):
            raise HTTPException(status_code=500, detail="Downloaded file could not be prepared.")

        background_tasks.add_task(cleanup_file, final_file)

        return FileResponse(
            path=final_file,
            media_type=media_type,
            filename=download_name
        )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Download failed: {str(e) or repr(e)}")


# Embedded Production Frontend JavaScript (No Demo Mode, Direct Live Railway Calls)
JS_CODE = """// OmniSave Production Frontend Logic (Live Railway Connected)
const API_BASE = window.location.origin.includes('http')
  ? window.location.origin
  : 'https://omnisave-video-downloader-production.up.railway.app';

let currentVideoData = null;

document.addEventListener('DOMContentLoaded', () => {
  lucide.createIcons();

  const urlInput = document.getElementById('video-url');
  const clearBtn = document.getElementById('clear-btn');

  if (urlInput && clearBtn) {
    urlInput.addEventListener('input', () => {
      if (urlInput.value.trim().length > 0) {
        clearBtn.classList.remove('hidden');
      } else {
        clearBtn.classList.add('hidden');
      }
    });
  }
});

async function pasteClipboard() {
  try {
    const text = await navigator.clipboard.readText();
    if (text) {
      const input = document.getElementById('video-url');
      input.value = text.trim();
      document.getElementById('clear-btn').classList.remove('hidden');
      input.focus();
    }
  } catch (err) {
    alert('Clipboard read permission denied. Please paste manually (Ctrl+V).');
  }
}

function clearInput() {
  const input = document.getElementById('video-url');
  input.value = '';
  document.getElementById('clear-btn').classList.add('hidden');
  document.getElementById('error-card').classList.add('hidden');
  document.getElementById('result-card').classList.add('hidden');
  input.focus();
}

function switchTab(type) {
  const videoBtn = document.getElementById('tab-video-btn');
  const audioBtn = document.getElementById('tab-audio-btn');
  const videoFormats = document.getElementById('video-formats');
  const audioFormats = document.getElementById('audio-formats');

  if (type === 'video') {
    videoBtn.className = 'px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition';
    audioBtn.className = 'px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition';
    videoFormats.classList.remove('hidden');
    audioFormats.classList.add('hidden');
  } else {
    audioBtn.className = 'px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition';
    videoBtn.className = 'px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition';
    audioFormats.classList.remove('hidden');
    videoFormats.classList.add('hidden');
  }
}

function detectPlatform(url) {
  const u = url.toLowerCase();
  if (u.includes('youtube.com') || u.includes('youtu.be')) {
    return { name: 'YouTube', color: 'bg-red-600' };
  }
  if (u.includes('tiktok.com')) {
    return { name: 'TikTok', color: 'bg-emerald-600' };
  }
  if (u.includes('instagram.com')) {
    return { name: 'Instagram', color: 'bg-gradient-to-r from-purple-500 to-pink-500' };
  }
  if (u.includes('facebook.com') || u.includes('fb.watch')) {
    return { name: 'Facebook', color: 'bg-blue-600' };
  }
  return { name: 'Social Video', color: 'bg-indigo-600' };
}

async function fetchVideoInfo() {
  const urlInput = document.getElementById('video-url');
  const url = urlInput.value.trim();
  const errorCard = document.getElementById('error-card');
  const resultCard = document.getElementById('result-card');
  const btnSpinner = document.getElementById('btn-spinner');
  const btnText = document.getElementById('btn-text');
  const btnIcon = document.getElementById('btn-icon');

  if (!url) {
    showError('Bara-e-karam koi valid video URL paste karein.');
    return;
  }

  errorCard.classList.add('hidden');
  resultCard.classList.add('hidden');
  btnSpinner.classList.remove('hidden');
  btnIcon.classList.add('hidden');
  btnText.innerText = 'Extracting...';

  try {
    const response = await fetch(`${API_BASE}/api/info?url=${encodeURIComponent(url)}`, {
      method: 'GET',
      headers: { 'Accept': 'application/json' }
    });

    if (!response.ok) {
      const errData = await response.json().catch(() => ({}));
      throw new Error(errData.detail || `Server error (${response.status}): Video extract nahi ho saki.`);
    }

    const data = await response.json();
    currentVideoData = data;
    renderVideoResult(data, url);

  } catch (error) {
    console.error('API Error:', error);
    showError(error.message || 'Server se connection establish nahi ho saka. Barah-e-karam link check karein.');
  } finally {
    btnSpinner.classList.add('hidden');
    btnIcon.classList.remove('hidden');
    btnText.innerText = 'Download Now';
  }
}

function renderVideoResult(data, sourceUrl) {
  const resultCard = document.getElementById('result-card');
  const platform = detectPlatform(sourceUrl);

  document.getElementById('res-thumbnail').src = data.thumbnail || 'https://images.unsplash.com/photo-1618005182384-a83a8bd57fbe?w=600&auto=format&fit=crop';
  document.getElementById('res-title').innerText = data.title || 'Extracted Social Video';
  document.getElementById('res-author').innerText = data.uploader || 'Creator';
  document.getElementById('res-duration').innerText = formatDuration(data.duration);

  const badge = document.getElementById('res-platform-badge');
  badge.className = `absolute top-2 left-2 px-2.5 py-0.5 rounded-md text-[11px] font-bold uppercase tracking-wider text-white flex items-center gap-1 ${platform.color}`;
  document.getElementById('res-platform-text').innerText = platform.name;

  const videoContainer = document.getElementById('video-formats');
  videoContainer.innerHTML = '';

  const formats = data.video_formats && data.video_formats.length > 0 ? data.video_formats : [
    { quality: 'Best Quality (Original)', ext: 'MP4', format_id: 'best', size: 'HD', note: 'Original' }
  ];

  formats.forEach(f => {
    const item = document.createElement('div');
    item.className = 'flex items-center justify-between p-3 rounded-xl bg-dark-800/90 border border-gray-700/60 hover:border-blue-500/50 transition';
    item.innerHTML = `
      <div class="flex items-center space-x-3">
        <span class="px-2 py-0.5 rounded text-[11px] font-bold bg-blue-500/20 text-blue-400 border border-blue-500/30">
          ${f.ext || 'MP4'}
        </span>
        <div>
          <div class="font-semibold text-sm text-gray-200 flex items-center gap-2">
            ${f.quality}
            ${f.note ? `<span class="text-[10px] text-gray-400 font-normal px-1.5 py-0.2 bg-gray-700 rounded">${f.note}</span>` : ''}
          </div>
          <div class="text-xs text-gray-400">${f.size || 'Auto'}</div>
        </div>
      </div>
      <button 
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'video', this)" 
        class="px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold rounded-lg flex items-center gap-1.5 shadow-md shadow-blue-600/20 transition cursor-pointer"
      >
        <i data-lucide="download" class="w-3.5 h-3.5"></i>
        <span>Download</span>
      </button>
    `;
    videoContainer.appendChild(item);
  });

  const audioContainer = document.getElementById('audio-formats');
  audioContainer.innerHTML = '';

  const audioFormats = data.audio_formats && data.audio_formats.length > 0 ? data.audio_formats : [
    { quality: 'High Quality (320 kbps)', ext: 'MP3', format_id: 'bestaudio/best', size: 'Audio' }
  ];

  audioFormats.forEach(f => {
    const item = document.createElement('div');
    item.className = 'flex items-center justify-between p-3 rounded-xl bg-dark-800/90 border border-gray-700/60 hover:border-violet-500/50 transition';
    item.innerHTML = `
      <div class="flex items-center space-x-3">
        <span class="px-2 py-0.5 rounded text-[11px] font-bold bg-purple-500/20 text-purple-400 border border-purple-500/30">
          ${f.ext || 'MP3'}
        </span>
        <div>
          <div class="font-semibold text-sm text-gray-200">${f.quality}</div>
          <div class="text-xs text-gray-400">${f.size || 'Auto'}</div>
        </div>
      </div>
      <button 
        onclick="downloadMedia('${encodeURIComponent(sourceUrl)}', '${f.format_id}', 'audio', this)" 
        class="px-4 py-2 bg-gradient-to-r from-purple-600 to-indigo-600 hover:from-purple-500 hover:to-indigo-500 text-white text-xs font-semibold rounded-lg flex items-center gap-1.5 shadow-md shadow-purple-600/20 transition cursor-pointer"
      >
        <i data-lucide="download" class="w-3.5 h-3.5"></i>
        <span>Download MP3</span>
      </button>
    `;
    audioContainer.appendChild(item);
  });

  resultCard.classList.remove('hidden');
  lucide.createIcons();
  resultCard.scrollIntoView({ behavior: 'smooth', block: 'center' });
}

function downloadMedia(encodedUrl, formatId, type, btnElement) {
  if (btnElement) {
    const originalContent = btnElement.innerHTML;
    btnElement.disabled = true;
    btnElement.classList.add('opacity-75');
    btnElement.innerHTML = `
      <div class="w-3.5 h-3.5 border-2 border-white border-t-transparent rounded-full animate-spin"></div>
      <span>Starting...</span>
    `;

    setTimeout(() => {
      btnElement.disabled = false;
      btnElement.classList.remove('opacity-75');
      btnElement.innerHTML = originalContent;
      lucide.createIcons();
    }, 4500);
  }

  const downloadUrl = `${API_BASE}/api/download?url=${encodedUrl}&format_id=${encodeURIComponent(formatId)}&type=${type}`;
  window.location.href = downloadUrl;
}

function showError(msg) {
  const errorCard = document.getElementById('error-card');
  document.getElementById('error-msg').innerText = msg;
  errorCard.classList.remove('hidden');
  errorCard.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
}

function formatDuration(sec) {
  if (!sec) return '00:00';
  const mins = Math.floor(sec / 60);
  const remainder = Math.floor(sec % 60);
  return `${mins.toString().padStart(2, '0')}:${remainder.toString().padStart(2, '0')}`;
}
"""

HTML_PAGE = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>OmniSave - Universal Social Video Downloader</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://unpkg.com/lucide@latest"></script>
  <script>
    tailwind.config = {{
      darkMode: 'class',
      theme: {{
        extend: {{
          colors: {{
            brand: {{
              50: '#eff6ff',
              500: '#3b82f6',
              600: '#2563eb',
              700: '#1d4ed8',
            }},
            dark: {{
              900: '#0b0f19',
              800: '#111827',
              700: '#1f2937',
              600: '#374151'
            }}
          }}
        }}
      }}
    }}
  </script>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@300;400;500;600;700;800&display=swap');
    body {{
      font-family: 'Plus Jakarta Sans', sans-serif;
    }}
    .glassmorphism {{
      background: rgba(17, 24, 39, 0.75);
      backdrop-filter: blur(16px);
      -webkit-backdrop-filter: blur(16px);
      border: 1px solid rgba(255, 255, 255, 0.08);
    }}
    .gradient-glow {{
      background: radial-gradient(circle at 50% 0%, rgba(59, 130, 246, 0.25) 0%, rgba(139, 92, 246, 0.15) 35%, transparent 70%);
    }}
  </style>
</head>
<body class="bg-dark-900 text-gray-100 min-h-screen flex flex-col relative overflow-x-hidden">
  <div class="absolute top-0 left-1/2 -translate-x-1/2 w-full max-w-7xl h-[500px] gradient-glow pointer-events-none -z-10"></div>

  <header class="w-full border-b border-gray-800/80 sticky top-0 bg-dark-900/80 backdrop-blur-md z-40">
    <div class="max-w-6xl mx-auto px-4 h-16 flex items-center justify-between">
      <div class="flex items-center space-x-3 cursor-pointer" onclick="location.reload()">
        <div class="w-10 h-10 rounded-xl bg-gradient-to-tr from-blue-600 via-indigo-600 to-violet-500 flex items-center justify-center shadow-lg shadow-blue-500/20">
          <i data-lucide="download-cloud" class="w-5 h-5 text-white"></i>
        </div>
        <span class="text-xl font-bold tracking-tight bg-gradient-to-r from-white via-gray-200 to-blue-400 bg-clip-text text-transparent">
          OmniSave<span class="text-blue-500">.io</span>
        </span>
      </div>

      <nav class="hidden md:flex items-center space-x-6 text-sm text-gray-400 font-medium">
        <a href="#how-it-works" class="hover:text-white transition">How it Works</a>
        <a href="#faq" class="hover:text-white transition">FAQ</a>
      </nav>

      <div class="flex items-center space-x-3">
        <span class="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-emerald-500/10 text-emerald-400 border border-emerald-500/20">
          <span class="w-2 h-2 rounded-full bg-emerald-400 animate-pulse"></span>
          Live Production API
        </span>
      </div>
    </div>
  </header>

  <main class="flex-grow max-w-4xl mx-auto px-4 py-12 md:py-16 w-full">
    <div class="text-center space-y-4 mb-10">
      <div class="inline-flex items-center gap-2 px-3.5 py-1.5 rounded-full bg-blue-500/10 border border-blue-500/20 text-blue-400 text-xs font-medium uppercase tracking-wider">
        <i data-lucide="sparkles" class="w-3.5 h-3.5"></i>
        All-in-One Social Video Downloader
      </div>
      <h1 class="text-3xl sm:text-5xl md:text-6xl font-extrabold tracking-tight text-white">
        Download Videos from <br class="hidden sm:inline">
        <span class="bg-gradient-to-r from-red-500 via-pink-500 to-blue-500 bg-clip-text text-transparent">
          Any Social Platform
        </span>
      </h1>
      <p class="text-gray-400 max-w-xl mx-auto text-base sm:text-lg">
        TikTok, YouTube, Facebook, and Instagram videos download karein bina watermark ke, high resolution (1080p, 720p, MP3) format mn.
      </p>
    </div>

    <div class="glassmorphism p-2 sm:p-3 rounded-2xl shadow-2xl mb-8">
      <form id="download-form" class="flex flex-col sm:flex-row items-center gap-2" onsubmit="event.preventDefault(); fetchVideoInfo();">
        <div class="relative flex-grow w-full flex items-center">
          <div class="absolute left-4 text-gray-500 pointer-events-none">
            <i data-lucide="link-2" class="w-5 h-5"></i>
          </div>
          <input 
            type="url" 
            id="video-url" 
            required 
            placeholder="Paste video link here (YouTube, TikTok, Facebook, Instagram)..." 
            class="w-full bg-dark-800/90 text-white placeholder-gray-500 text-sm sm:text-base pl-12 pr-28 py-4 rounded-xl border border-gray-700/60 focus:border-blue-500 focus:outline-none focus:ring-2 focus:ring-blue-500/20 transition"
          >
          <div class="absolute right-3 flex items-center space-x-1.5">
            <button 
              type="button" 
              id="clear-btn" 
              onclick="clearInput()" 
              title="Clear" 
              class="hidden p-1.5 text-gray-400 hover:text-white rounded-lg hover:bg-gray-700 transition"
            >
              <i data-lucide="x" class="w-4 h-4"></i>
            </button>
            <button 
              type="button" 
              id="paste-btn" 
              onclick="pasteClipboard()" 
              class="inline-flex items-center gap-1 px-3 py-1.5 text-xs font-semibold bg-gray-700/70 hover:bg-gray-700 text-gray-200 rounded-lg border border-gray-600/50 transition cursor-pointer"
            >
              <i data-lucide="clipboard" class="w-3.5 h-3.5"></i>
              Paste
            </button>
          </div>
        </div>

        <button 
          type="submit" 
          id="fetch-btn" 
          class="w-full sm:w-auto px-7 py-4 bg-gradient-to-r from-blue-600 to-indigo-600 hover:from-blue-500 hover:to-indigo-500 text-white font-semibold rounded-xl flex items-center justify-center gap-2 shadow-lg shadow-blue-600/30 transition transform active:scale-95 whitespace-nowrap"
        >
          <span id="btn-text">Download Now</span>
          <i data-lucide="arrow-right" id="btn-icon" class="w-5 h-5"></i>
          <div id="btn-spinner" class="hidden w-5 h-5 border-2 border-white border-t-transparent rounded-full animate-spin"></div>
        </button>
      </form>

      <div class="flex flex-wrap items-center justify-center gap-3 pt-3.5 pb-1 text-xs text-gray-400">
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="youtube" class="w-4 h-4 text-red-500"></i> YouTube
        </span>
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="music-2" class="w-4 h-4 text-cyan-400"></i> TikTok (No Watermark)
        </span>
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="instagram" class="w-4 h-4 text-pink-500"></i> Instagram Reels
        </span>
        <span class="flex items-center gap-1.5 px-3 py-1 rounded-full bg-dark-800 border border-gray-700/50 text-gray-300">
          <i data-lucide="facebook" class="w-4 h-4 text-blue-500"></i> Facebook
        </span>
      </div>
    </div>

    <div id="error-card" class="hidden mb-8 p-4 rounded-xl bg-red-500/10 border border-red-500/30 text-red-400 flex items-start gap-3">
      <i data-lucide="alert-circle" class="w-5 h-5 flex-shrink-0 mt-0.5"></i>
      <div>
        <h4 class="font-semibold text-sm">Download Error</h4>
        <p id="error-msg" class="text-xs text-red-300/90 mt-0.5">Link invalid hai ya video private hai. Bara-e-karam link check karein.</p>
      </div>
    </div>

    <div id="result-card" class="hidden glassmorphism rounded-2xl p-6 sm:p-8 shadow-2xl mb-12 border border-gray-800 transition-all">
      <div class="flex flex-col lg:flex-row gap-6 items-start">
        <div class="relative w-full lg:w-72 flex-shrink-0 rounded-xl overflow-hidden bg-black/50 aspect-video shadow-md border border-gray-700/50">
          <img id="res-thumbnail" src="" alt="Thumbnail" class="w-full h-full object-cover">
          <div class="absolute bottom-2 right-2 px-2 py-0.5 rounded-md bg-black/80 text-[11px] font-mono text-white">
            <span id="res-duration">00:00</span>
          </div>
          <div id="res-platform-badge" class="absolute top-2 left-2 px-2.5 py-0.5 rounded-md text-[11px] font-bold uppercase tracking-wider bg-red-600 text-white flex items-center gap-1">
            <span id="res-platform-text">YouTube</span>
          </div>
        </div>

        <div class="flex-grow w-full">
          <h2 id="res-title" class="text-lg sm:text-xl font-bold text-white leading-snug line-clamp-2 mb-2">
            Video Title
          </h2>
          <div class="flex items-center gap-4 text-xs text-gray-400 mb-5">
            <span class="flex items-center gap-1">
              <i data-lucide="user" class="w-3.5 h-3.5 text-gray-500"></i>
              <span id="res-author">Author</span>
            </span>
            <span class="flex items-center gap-1">
              <i data-lucide="check-circle" class="w-3.5 h-3.5 text-emerald-400"></i>
              <span id="res-views">Direct HD Stream</span>
            </span>
          </div>

          <div class="flex border-b border-gray-700/60 mb-4 gap-2">
            <button 
              id="tab-video-btn" 
              onclick="switchTab('video')" 
              class="px-4 py-2 text-sm font-semibold text-white rounded-t-lg bg-blue-600 flex items-center gap-1.5 transition"
            >
              <i data-lucide="video" class="w-4 h-4"></i>
              Video (MP4)
            </button>
            <button 
              id="tab-audio-btn" 
              onclick="switchTab('audio')" 
              class="px-4 py-2 text-sm font-medium text-gray-400 hover:text-white rounded-t-lg hover:bg-gray-800 flex items-center gap-1.5 transition"
            >
              <i data-lucide="music" class="w-4 h-4"></i>
              Audio (MP3)
            </button>
          </div>

          <div id="video-formats" class="space-y-2.5"></div>
          <div id="audio-formats" class="hidden space-y-2.5"></div>
        </div>
      </div>
    </div>

    <div id="how-it-works" class="grid grid-cols-1 md:grid-cols-3 gap-6 pt-6 mb-16">
      <div class="glassmorphism p-6 rounded-2xl border border-gray-800 text-center">
        <div class="w-12 h-12 rounded-xl bg-blue-500/10 border border-blue-500/20 text-blue-400 flex items-center justify-center mx-auto mb-4">
          <i data-lucide="copy" class="w-6 h-6"></i>
        </div>
        <h3 class="font-bold text-white text-base mb-1">1. Copy Video URL</h3>
        <p class="text-xs text-gray-400 leading-relaxed">
          TikTok, YouTube Shorts, Instagram Reels ya Facebook video ka link copy karein.
        </p>
      </div>

      <div class="glassmorphism p-6 rounded-2xl border border-gray-800 text-center">
        <div class="w-12 h-12 rounded-xl bg-indigo-500/10 border border-indigo-500/20 text-indigo-400 flex items-center justify-center mx-auto mb-4">
          <i data-lucide="sliders" class="w-6 h-6"></i>
        </div>
        <h3 class="font-bold text-white text-base mb-1">2. Choose Format</h3>
        <p class="text-xs text-gray-400 leading-relaxed">
          Apni marzi ka format aur quality select karein jesy 1080p, 720p, ya direct MP3 Audio.
        </p>
      </div>

      <div class="glassmorphism p-6 rounded-2xl border border-gray-800 text-center">
        <div class="w-12 h-12 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-400 flex items-center justify-center mx-auto mb-4">
          <i data-lucide="check-circle-2" class="w-6 h-6"></i>
        </div>
        <h3 class="font-bold text-white text-base mb-1">3. Fast Download</h3>
        <p class="text-xs text-gray-400 leading-relaxed">
          High-speed download button dabayein or video bina kisi watermark ke save karein.
        </p>
      </div>
    </div>

    <div id="faq" class="glassmorphism p-8 rounded-2xl border border-gray-800 mb-12">
      <h3 class="text-xl font-bold text-white mb-6 flex items-center gap-2">
        <i data-lucide="help-circle" class="w-5 h-5 text-blue-400"></i>
        Aksar Poochey Janay Walay Sawalat (FAQ)
      </h3>
      <div class="space-y-4 text-sm">
        <div class="border-b border-gray-800/80 pb-3">
          <h4 class="font-semibold text-gray-200 mb-1">Kia ye website bilkul free ha?</h4>
          <p class="text-xs text-gray-400">Ji haan! Ye tool 100% free hai aur koi subscription ya account creation ki zaroorat nahi hai.</p>
        </div>
        <div class="border-b border-gray-800/80 pb-3">
          <h4 class="font-semibold text-gray-200 mb-1">Kia TikTok videos bina watermark ke download hongi?</h4>
          <p class="text-xs text-gray-400">Beshak, hamara backend scraper TikTok ki original HD video directly extract karta hai bina kisi watermark ke.</p>
        </div>
        <div class="border-b border-gray-800/80 pb-3">
          <h4 class="font-semibold text-gray-200 mb-1">Download kahan save hoga?</h4>
          <p class="text-xs text-gray-400">Aap k browser ka default Downloads folder (mobile ya PC) mn video direct save ho jayegi.</p>
        </div>
      </div>
    </div>
  </main>

  <footer class="w-full border-t border-gray-800/80 py-8 bg-dark-900 text-center text-xs text-gray-500">
    <div class="max-w-6xl mx-auto px-4 flex flex-col sm:flex-row items-center justify-between gap-4">
      <p>&copy; 2026 OmniSave Downloader. All rights reserved.</p>
      <p class="text-gray-600">Educational purpose only. Respect platform copyright & terms of service.</p>
    </div>
  </footer>

  <script>
{JS_CODE}
  </script>
</body>
</html>
"""


@app.get("/")
def serve_index():
    return HTMLResponse(content=HTML_PAGE, headers=NO_CACHE_HEADERS)


@app.get("/app.js")
def serve_app_js():
    return Response(content=JS_CODE, media_type="application/javascript", headers=NO_CACHE_HEADERS)


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
