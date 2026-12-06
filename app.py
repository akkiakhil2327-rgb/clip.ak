import os
import re
import shutil
import subprocess
import tempfile
import zipfile
import yt_dlp

from pathlib import Path
from fastapi import FastAPI, UploadFile, HTTPException, File, Form
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
import imageio_ffmpeg

app = FastAPI(title="ClipMaster AI")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()


@app.post("/clips/url")
async def create_clips_from_url(
    url: str = Form(...),
    count: int = Form(10)
):
    if not 1 <= count <= 10:
        raise HTTPException(400, "Choose between 1 and 10 clips")

    if not url.startswith(("https://", "http://")):
        raise HTTPException(400, "Invalid video URL")

    temp_dir = tempfile.mkdtemp()

    try:
        video_path = Path(temp_dir) / "video.mp4"

        options = {
            "format": "best[ext=mp4]/best",
            "outtmpl": str(video_path),
            "noplaylist": True,
            "max_filesize": 500 * 1024 * 1024,
        }

        with yt_dlp.YoutubeDL(options) as ydl:
            ydl.download([url])

        if not video_path.exists():
            raise HTTPException(400, "Video download failed")

        clips_dir = Path(temp_dir) / "clips"
        clips_dir.mkdir()

        clips = make_clips(video_path, clips_dir, count)

        if not clips:
            raise HTTPException(500, "Could not create clips")

        zip_path = Path(temp_dir) / "clips.zip"

        with zipfile.ZipFile(zip_path, "w") as archive:
            for clip in clips:
                archive.write(clip, clip.name)

        return FileResponse(
            zip_path,
            filename="ClipMasterAI_Clips.zip",
            media_type="application/zip"
        )

    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(500, f"Processing failed: {error}")
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)

@app.get("/")
def home():
    return FileResponse("index.html")



@app.get("/health")
def health():
    return {"status": "healthy"}


def run(command):
    result = subprocess.run(
        command, capture_output=True, text=True
    )
    if result.returncode != 0:
        raise RuntimeError(result.stderr[-1500:])
    return result


def get_duration(path):
    result = subprocess.run(
        [FFMPEG, "-i", str(path)],
        capture_output=True, text=True
    )
    match = re.search(
        r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)",
        result.stderr
    )
    if not match:
        raise ValueError("Video duration not found")
    h, m, s = match.groups()
    return int(h)*3600 + int(m)*60 + float(s)


def make_clips(input_path, workdir, count):
    duration = get_duration(input_path)

    if duration < count:
        raise ValueError("Video is too short")

    output_dir = Path(workdir) / "clips"
    output_dir.mkdir()

    segment = duration / count
    clips = []

    for i in range(count):
        start = i * segment
        output = output_dir / f"clip_{i+1}.mp4"

        run([
            FFMPEG, "-y",
            "-ss", str(start),
            "-i", str(input_path),
            "-t", str(segment),
            "-c:v", "libx264",
            "-preset", "veryfast",
            "-c:a", "aac",
            "-movflags", "+faststart",
            str(output)
        ])

        clips.append(output)

    zip_path = Path(workdir) / "clips.zip"

    with zipfile.ZipFile(
        zip_path, "w", zipfile.ZIP_DEFLATED
    ) as archive:
        for clip in clips:
            archive.write(clip, arcname=clip.name)

    return zip_path


def download_permitted_video(url, destination):
    import yt_dlp

    options = {
        "format": "best[ext=mp4]/best",
        "outtmpl": str(destination),
        "noplaylist": True,
        "max_filesize": 200 * 1024 * 1024,
    }

    with yt_dlp.YoutubeDL(options) as downloader:
        downloader.download([url])


def zip_response(zip_path, workdir):
    return FileResponse(
        zip_path,
        filename="clipmaster-clips.zip",
        media_type="application/zip",
        background=BackgroundTask(
            shutil.rmtree, workdir, ignore_errors=True
        )
    )


@app.post("/clips")
async def create_clips(
    video: UploadFile = File(...),
    count: int = 10
):
    if count < 1 or count > 50:
        raise HTTPException(400, "Choose 1 to 50 clips")

    suffix = Path(video.filename or "").suffix.lower()

    if suffix not in [".mp4", ".mov", ".mkv", ".webm"]:
        raise HTTPException(400, "Unsupported video format")

    workdir = tempfile.mkdtemp(prefix="clipmaster_")

    try:
        input_path = Path(workdir) / ("input" + suffix)
        size = 0

        with open(input_path, "wb") as f:
            while True:
                chunk = await video.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > 200 * 1024 * 1024:
                    raise HTTPException(413, "Maximum size is 200 MB")
                f.write(chunk)

        zip_path = make_clips(input_path, workdir, count)
        return zip_response(zip_path, workdir)

    except HTTPException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    except Exception as error:
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(500, str(error))
    finally:
        await video.close()


@app.post("/clips/url")
async def create_clips_from_url(
    url: str = Form(...),
    count: int = Form(10)
):
    if count < 1 or count > 50:
        raise HTTPException(400, "Choose 1 to 50 clips")

    if not re.match(r"^https://(www\.)?(youtube\.com|youtu\.be)/", url):
        raise HTTPException(400, "Enter a valid YouTube HTTPS URL")

    workdir = tempfile.mkdtemp(prefix="clipmaster_")

    try:
        input_path = Path(workdir) / "input.mp4"

        download_permitted_video(url, input_path)

        if not input_path.exists():
            raise RuntimeError("Video download failed")

        if input_path.stat().st_size > 200 * 1024 * 1024:
            raise HTTPException(413, "Maximum size is 200 MB")

        zip_path = make_clips(input_path, workdir, count)
        return zip_response(zip_path, workdir)

    except HTTPException:
        shutil.rmtree(workdir, ignore_errors=True)
        raise
    except Exception as error:
        shutil.rmtree(workdir, ignore_errors=True)
        raise HTTPException(500, str(error))
