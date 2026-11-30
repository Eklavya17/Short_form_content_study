"""Run the Qwen annotation batch and save a result for each video."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .backends import Qwen
from .export import export
from .media import Media, Transcriber, write_json
from .prompts import PROMPT_VERSION, coarse_prompt, repair_prompt
from .schema import Video, clamp_end_overruns, parse_response, validate


ANNOTATION_SETTINGS = {
    "model_id": "Qwen/Qwen3-VL-8B-Instruct",
    "gpu_id": 0,
    "frames": 32,
    "visual_only": False,
    "asr_model": "small",
    "max_new_tokens": 8192,
    "retries": 1,
    "seed": 1,
}


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def annotate(path: Path, duration: float, backend: Qwen, options: dict,
             transcript: dict | None) -> tuple[dict, list[str]]:
    """Return the validated draft, retrying with any validation errors."""
    prompt = coarse_prompt(duration, transcript)
    errors = []
    previous_response = ""

    for _ in range(options["retries"] + 1):
        request = repair_prompt(prompt, previous_response, errors) if errors else prompt
        previous_response, truncated = backend.generate(path, request, options["frames"])

        try:
            if truncated:
                budget = options["max_new_tokens"]
                errors = [f"Response reached its {budget}-token limit without an end token; "
                          "annotation may be incomplete. Use shorter evidence/summary or a model with a larger context."]
            else:
                draft = parse_response(previous_response)
                clamp_warnings = clamp_end_overruns(draft, duration)
                errors, warnings = validate(draft, duration)
        except (ValueError, TypeError, KeyError) as error:
            errors = [str(error)]

        if not errors:
            return draft, clamp_warnings + warnings

    raise ValueError("Invalid model response: " + "; ".join(errors))


def run(videos: list[Video], media: Media, output: Path) -> int:
    output.mkdir(parents=True, exist_ok=True)
    failures, backend = 0, None
    options = {**ANNOTATION_SETTINGS, "media_dir": str(media.media_dir) if media.media_dir else None}
    # set up the transcriber
    transcriber = Transcriber(options["asr_model"])
    configuration = {"prompt_version": PROMPT_VERSION, "options": options}
    manifest_path = output / "manifest.json"
    if manifest_path.exists() and json.loads(manifest_path.read_text()).get("configuration") != configuration:
        raise ValueError("Run configuration changed; use a different --output directory")
    manifest = {"created_at": now(), "configuration": configuration, "video_ids": [v.id for v in videos]}
    write_json(manifest_path, manifest)

    # loop through videos
    for index, video in enumerate(videos, 1):
        # create the json output path for this video
        destination = output / "results" / (video.id + ".json")
        source_stamp = {}
        local_path = media.local_source(video)
        if local_path is not None and local_path.is_file():
            stat = local_path.stat()
            source_stamp = {"path": str(local_path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns}
        if destination.exists():
            saved = json.loads(destination.read_text())
            if saved.get("configuration") != configuration:
                raise ValueError(f"{video.id}: saved prompt or settings changed; use a different --output directory")
            if saved.get("video") != video.__dict__ or saved.get("local_source") != source_stamp:
                raise ValueError(f"{video.id}: saved video inputs changed; use a different --output directory")
            print(f"[{index}/{len(videos)}] {video.id}: already processed ({saved['status']}); skipped", flush=True)
            continue
        print(f"[{index}/{len(videos)}] {video.id}: processing", flush=True)
        result = {"video": video.__dict__, "local_source": source_stamp, "configuration": configuration,
                  "status": "error", "annotation": None, "errors": [], "warnings": []}
        initializing = False
        try:
            with media.acquire(video) as (path, info):
                duration = info["duration_s"]
                result["media"] = {"duration_s": duration}
                transcript = None
                reported_duration = video.metadata.get("duration_seconds", "")
                if reported_duration:
                    try:
                        if abs(float(reported_duration) - duration) > 1:
                            result["warnings"].append("CSV duration differs from measured duration by more than one second")
                    except ValueError:
                        result["warnings"].append("CSV duration_seconds is not numeric; using measured duration")
                if info["has_audio"]:
                    # obtain a transcript for videos with audio
                    transcript = transcriber.transcribe(path)
                    if not transcript["segments"]:
                        result["warnings"].append("No speech transcribed; review clips whose meaning depends on audio")
                if backend is None:
                    initializing = True
                    backend = Qwen(options["model_id"], options["gpu_id"], options["seed"], options["max_new_tokens"])
                    backend.load()  # Fail early on unavailable weights/GPU, before attempting model inference.
                    initializing = False
                # annotate the video using the model and transcript
                annotation, warnings = annotate(path, duration, backend, options, transcript)
                if info["has_audio"]:
                    warnings.append("Non-speech audio was not analyzed by Qwen")
            result["annotation"] = annotation
            result["warnings"].extend(warnings)
            result["status"] = "draft"
        except Exception as error:
            failures += 1
            result["errors"] = [f"{type(error).__name__}: {error}"]
            print(f"  FAILED: {result['errors'][0]}", flush=True)
            # A failed model load is a batch-level problem: save this item and stop.
            if initializing:
                write_json(destination, result)
                export(output)
                raise
        write_json(destination, result)
    export(output)
    return failures
