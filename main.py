import os
import shutil
import tempfile
from pathlib import Path
from typing import Optional
from fastapi import FastAPI, HTTPException, Query, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
import yt_dlp

# Automatically add static ffmpeg to PATH if installed (works across Render & Linux)
try:
    import static_ffmpeg
    static_ffmpeg.add_paths(weak=True)
except Exception:
    pass

app = FastAPI(title="OmniSave Universal Video Downloader API")

# Enable CORS for local testing & web clients
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

TEMP_DIR = Path(tempfile.gettempdir()) / "omnisave_downloads"
TEMP_DIR.mkdir(parents=True, exist_ok=True)
BASE_DIR = Path(__file__).resolve().parent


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
        return "Unknown size"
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
    ydl_opts = {
        'quiet': True,
        'no_warnings': True,
        'skip_download': True,
        'noplaylist': True,
        'impersonate': 'chrome',
    }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if not info:
                raise HTTPException(status_code=400, detail="Could not extract video details")

            title = info.get('title', 'Social Video')
            thumbnail = info.get('thumbnail', '')
            duration = info.get('duration', 0)
            uploader = info.get('uploader') or info.get('channel') or info.get('extractor_key', 'Creator')

            formats = info.get('formats', [])
            video_formats = []
            audio_formats = []

            # Track seen heights to avoid duplicates
            seen_heights = set()
            standard_resolutions = [1080, 720, 480, 360]

            # Categorize video formats
            for f in formats:
                height = f.get('height')
                ext = f.get('ext', 'mp4')
                vcodec = f.get('vcodec', 'none')
                filesize = f.get('filesize') or f.get('filesize_approx')

                if height and height in standard_resolutions and height not in seen_heights and vcodec != 'none':
                    seen_heights.add(height)
                    quality_label = f"{height}p"
                    if height >= 1080:
                        quality_label += " Full HD"
                    elif height >= 720:
                        quality_label += " HD"
                    else:
                        quality_label += " SD"

                    video_formats.append({
                        "quality": quality_label,
                        "ext": "MP4",
                        "format_id": f.get('format_id') or str(height),
                        "height": height,
                        "size": format_bytes(filesize),
                        "note": "Crisp" if height >= 720 else "Fast"
                    })

            # Sort video formats descending by resolution
            video_formats.sort(key=lambda x: x.get('height', 0), reverse=True)

            # Fallback if no specific resolution parsed (common for TikTok or IG single stream)
            if not video_formats:
                video_formats.append({
                    "quality": "HD Best Quality",
                    "ext": "MP4",
                    "format_id": "best",
                    "size": format_bytes(info.get('filesize') or info.get('filesize_approx')),
                    "note": "Original Stream"
                })

            # Audio extraction options
            audio_formats.append({
                "quality": "High Quality (320 kbps)",
                "ext": "MP3",
                "format_id": "bestaudio/best",
                "size": "~5 MB"
            })
            audio_formats.append({
                "quality": "Standard (128 kbps)",
                "ext": "MP3",
                "format_id": "worstaudio/bestaudio",
                "size": "~2.5 MB"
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
        raise HTTPException(status_code=400, detail=f"Error extracting video: {str(e)}")


@app.get("/api/download")
def download_video(
    background_tasks: BackgroundTasks,
    url: str = Query(...),
    format_id: str = Query("best"),
    type: str = Query("video", regex="^(video|audio)$")
):
    """
    Downloads and streams the video or audio file to the user's browser.
    """
    out_template = str(TEMP_DIR / "%(id)s_%(title).50s.%(ext)s")

    if type == "audio":
        ydl_opts = {
            'format': 'bestaudio/best',
            'outtmpl': out_template,
            'impersonate': 'chrome',
            'postprocessors': [{
                'key': 'FFmpegExtractAudio',
                'preferredcodec': 'mp3',
                'preferredquality': '192',
            }],
            'quiet': True,
        }
    else:
        # For standard video with audio merged
        format_selector = f"{format_id}+bestaudio/best" if format_id.isdigit() else "bestvideo+bestaudio/best"
        ydl_opts = {
            'format': format_selector,
            'outtmpl': out_template,
            'merge_output_format': 'mp4',
            'impersonate': 'chrome',
            'quiet': True,
        }

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            filename = ydl.prepare_filename(info)

            # Check if post-processed extension changed (e.g. mp3)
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

            # Queue cleanup after response finishes
            background_tasks.add_task(cleanup_file, final_file)

            return FileResponse(
                path=final_file,
                media_type=media_type,
                filename=download_name
            )

    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Download failed: {str(e)}")


# Serve frontend index.html and assets dynamically (supports flat root or frontend/ folder)
@app.get("/")
def serve_index():
    if (BASE_DIR / "index.html").exists():
        return FileResponse(str(BASE_DIR / "index.html"))
    if (BASE_DIR / "frontend" / "index.html").exists():
        return FileResponse(str(BASE_DIR / "frontend" / "index.html"))
    return {"message": "OmniSave API is online"}


@app.get("/app.js")
def serve_app_js():
    if (BASE_DIR / "app.js").exists():
        return FileResponse(str(BASE_DIR / "app.js"), media_type="application/javascript")
    if (BASE_DIR / "frontend" / "app.js").exists():
        return FileResponse(str(BASE_DIR / "frontend" / "app.js"), media_type="application/javascript")
    raise HTTPException(status_code=404, detail="app.js not found")


# Mount static directory if frontend exists
if (BASE_DIR / "frontend").exists():
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "frontend")), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
