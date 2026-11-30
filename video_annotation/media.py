"""Find or download videos, probe their streams, and transcribe speech."""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlparse

from .schema import Video


def write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")
    os.replace(temporary, path)


class Media:
    def __init__(self, tools_env: str | None = None, media_dir: Path | None = None):
        self.tools_env, self.media_dir = tools_env, media_dir

    def command(self, arguments: list[str], timeout: int = 600) -> str:
        prefix = ["conda", "run", "--no-capture-output", "-n", self.tools_env] if self.tools_env else []
        result = subprocess.run(prefix + arguments, stdout=subprocess.PIPE, text=True, timeout=timeout, check=True)
        return result.stdout

    def probe(self, path: Path) -> dict:
        raw = json.loads(self.command(["ffprobe", "-v", "error", "-show_format", "-show_streams",
                                       "-of", "json", str(path)]))
        video_stream = next(stream for stream in raw["streams"] if stream["codec_type"] == "video")
        duration = float(raw["format"].get("duration") or video_stream.get("duration", 0))
        if not 0 < duration < 3600:
            raise ValueError(f"Expected a short video; measured duration is {duration}")
        return {"duration_s": duration, "has_audio": any(s["codec_type"] == "audio" for s in raw["streams"])}

    def local_source(self, video: Video) -> Path | None:
        if self.media_dir:
            for suffix in (".mp4", ".webm", ".mov", ".mkv"):
                existing = self.media_dir / (video.id + suffix)
                if existing.is_file():
                    return existing
        if not urlparse(video.source).scheme:
            return Path(video.source)
        return None

    @contextmanager
    def acquire(self, video: Video) -> Iterator[tuple[Path, dict]]:
        """Use a local video or download it for the duration of processing."""
        path = self.local_source(video)
        if path is not None:
            yield path, self.probe(path)
            return

        with TemporaryDirectory(prefix="annotation-") as temporary:
            path = Path(temporary) / (video.id + ".mp4")
            self.command(["yt-dlp", "--no-playlist", "--no-progress", "--no-warnings", "--retries", "3",
                          "--socket-timeout", "30", "-f",
                          "bv[height<=720][vcodec^=avc1][ext=mp4]+ba[ext=m4a]/b[height<=720][ext=mp4]/best[height<=?720]",
                          "--merge-output-format", "mp4", "--remux-video", "mp4",
                          "-o", str(path), "--", video.source])
            yield path, self.probe(path)


class Transcriber:
    """Qwen receives timestamped speech as text; non-speech sound is not represented."""

    def __init__(self, model: str):
        self.model_name = model
        self.model = None

    def transcribe(self, video: Path) -> dict:
        if self.model is None:
            from faster_whisper import WhisperModel
            self.model = WhisperModel(self.model_name, device="cpu", compute_type="int8")
        segments, _ = self.model.transcribe(str(video), beam_size=5)
        return {"segments": [{"start_s": s.start, "end_s": s.end, "text": s.text} for s in segments]}
