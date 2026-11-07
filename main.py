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
BASE_DIR = Path(__file__).resolve().parent


def get_base_ydl_opts():
    """Helper to return base yt-dlp options with anti-bot impersonation"""
    opts = {
        'quiet': True,
        'no_warnings': True,
        'noplaylist': True,
    }
    try:
        from yt_dlp.networking.impersonate import ImpersonateTarget
        opts['impersonate'] = ImpersonateTarget.from_str('chrome')
    except Exception:
        pass
    return opts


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
    ydl_opts = get_base_ydl_opts()
    ydl_opts['skip_download'] = True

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

            seen_res = set()
            standard_resolutions = [2160, 1440, 1080, 720, 576, 540, 480, 360, 240]

            for f in formats:
                width = f.get('width')
                height = f.get('height')
                vcodec = f.get('vcodec', 'none')
                filesize = f.get('filesize') or f.get('filesize_approx')

                if vcodec == 'none' or not height:
                    continue

                # Handle both horizontal (1920x1080) and vertical (1080x1920) videos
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
        raise HTTPException(status_code=400, detail=f"Error extracting video: {str(e)}")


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
    ydl_opts = get_base_ydl_opts()
    ydl_opts['outtmpl'] = out_template

    if type == "audio":
        ydl_opts['format'] = 'bestaudio/best'
        ydl_opts['postprocessors'] = [{
            'key': 'FFmpegExtractAudio',
            'preferredcodec': 'mp3',
            'preferredquality': '192',
        }]
    else:
        if format_id == "best":
            format_selector = "bestvideo+bestaudio/best"
        elif format_id.isdigit():
            format_selector = f"bestvideo[height<={format_id}]+bestaudio/best[height<={format_id}]/best"
        else:
            format_selector = f"{format_id}+bestaudio/{format_id}/best"

        ydl_opts['format'] = format_selector
        ydl_opts['merge_output_format'] = 'mp4'

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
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
        raise HTTPException(status_code=500, detail=f"Download failed: {str(e)}")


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


if (BASE_DIR / "frontend").exists():
    app.mount("/static", StaticFiles(directory=str(BASE_DIR / "frontend")), name="static")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host="0.0.0.0", port=8000, reload=True)
