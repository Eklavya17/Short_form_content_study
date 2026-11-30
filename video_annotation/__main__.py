"""Run a Qwen annotation batch."""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

# Custom imports
from .media import Media
from .pipeline import run
from .schema import Video, read_manifest

def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description="Annotate video phases and payoffs with Qwen and prompt v1.4.")
    result.add_argument("--csv", type=Path, required=True)
    result.add_argument("--output", type=Path, required=True)
    result.add_argument("--limit", type=int)
    result.add_argument("--per-category", type=int, help="Select the first N videos in each category")
    result.add_argument("--media-dir", type=Path, help="Reuse local <video_id>.mp4/webm/mov/mkv files")
    result.add_argument("--tools-env", help="Run media tools via conda run -n ENV")
    return result

def select_videos(csv_path: Path, args: argparse.Namespace) -> list[Video]:
    videos = read_manifest(csv_path)
    if args.per_category:
        counts, selected = Counter(), []
        for video in videos:
            if counts[video.category] < args.per_category:
                # selecting a video from that category
                selected.append(video)
                counts[video.category] += 1
        videos = selected
    # Apply the overall limit after per-category selection.
    if args.limit is not None:
        videos = videos[:args.limit]
    assert len(videos) > 0, "No videos selected"
    return videos

def main() -> int:
    args = parser().parse_args()

    # obtaining the output and CSV paths
    output = args.output.expanduser().resolve()
    csv_path = args.csv.expanduser().resolve()
    media_dir = args.media_dir.expanduser().resolve() if args.media_dir else None

    # obtaining the selected videos
    videos = select_videos(csv_path, args)

    # obtaining the media handler
    media = Media(tools_env=args.tools_env, media_dir=media_dir)

    # initiating the annotation run
    return 1 if run(videos, media, output) else 0

if __name__ == "__main__":
    sys.exit(main())
