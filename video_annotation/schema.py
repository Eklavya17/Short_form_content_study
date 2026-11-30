"""Input manifest, response parsing, and annotation validation."""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PHASES = {"hook", "setup", "development", "buildup", "payoff"}
HOOKS = {"explicit_promise", "question", "surprising_visual", "none"}
STRUCTURES = {"terminal_primary", "loops_only", "hybrid_loops_to_terminal", "none"}


@dataclass(frozen=True)
class Video:
    id: str
    source: str
    title: str
    category: str
    metadata: dict

def read_manifest(path: Path) -> list[Video]:
    """Accept targeted_shorts.csv and the study's older CSV column names."""
    videos = {}
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        for line, raw in enumerate(reader, 2):
            row = {(k or "").strip(): (v or "").strip() for k, v in raw.items()}
            if not any(row.values()):
                continue
            source = row.get("video_path") or row.get("Cloudflare URL") or row.get("url") or row.get("URL")
            video_id = row.get("video_id", "")
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", video_id):
                raise ValueError(f"CSV line {line}: supply a safe video_id (letters, numbers, _ or -)")
            video = Video(video_id, source, row.get("title") or row.get("Title", ""),
                          row.get("category") or row.get("Standardized Topic Category", ""), row)
            videos[video_id] = video
    return list(videos.values())

def parse_response(text: str) -> dict:
    """Tolerate surrounding prose/fences, but never eval or repair malformed JSON."""
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", text):
        try:
            value, _ = decoder.raw_decode(text[match.start():])
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    raise ValueError("Model did not return a valid JSON object")


def number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def clamp_end_overruns(annotation: dict, duration: float) -> list[str]:
    """Clamp small end-time overruns before validation and report each correction."""
    warnings = []
    for key, label in (("segments", "segment"), ("loops", "loop")):
        intervals = annotation.get(key)
        if not isinstance(intervals, list):
            continue
        for index, interval in enumerate(intervals, 1):
            if not isinstance(interval, dict):
                continue
            start, end = interval.get("start_s"), interval.get("end_s")
            if number(start) and number(end) and 0 <= start < duration < end <= duration + 0.3:
                interval["end_s"] = duration
                warnings.append(f"{label} {index}: clamped end from {end:g}s to {duration:g}s (clip duration)")
    return warnings


def validate(annotation: dict, duration: float) -> tuple[list[str], list[str]]:
    """Reject unusable data; flag approximate narrative coding without blocking export.

    Timing/labels are never rewritten. Approximate loop detail produces warnings;
    contradictions between the overall structure, loops and primary payoff are
    errors so the model can correct its draft before export.
    """
    errors, warnings = [], []
    if not isinstance(annotation, dict):
        return ["Annotation must be an object"], []
    if not isinstance(annotation.get("structure"), str) or annotation["structure"] not in STRUCTURES:
        errors.append("Unknown or missing structure")
    if not isinstance(annotation.get("summary"), str) or not annotation["summary"].strip():
        errors.append("Missing narrative summary")
    segments, loops = annotation.get("segments"), annotation.get("loops")
    if not isinstance(segments, list) or not segments:
        return errors + ["segments must be a nonempty list"], warnings
    if not isinstance(loops, list):
        return errors + ["loops must be a list (possibly empty)"], warnings

    def interval(item, name):
        if not isinstance(item, dict):
            errors.append(f"{name}: must be an object")
            return False
        start, end = item.get("start_s"), item.get("end_s")
        if not number(start) or not number(end) or not (0 <= start < end <= duration + 0.05):
            errors.append(f"{name}: invalid interval {start!r}..{end!r} for duration {duration:.3f}")
            return False
        return True

    valid_segments = []
    for i, segment in enumerate(segments):
        name = f"segment {i + 1}"
        if not interval(segment, name):
            continue
        valid_segments.append(segment)
        required = {"start_s", "end_s", "phase", "payoff_level", "loop_id", "hook_mechanism", "evidence", "uncertain"}
        if required - segment.keys():
            errors.append(f"{name}: missing fields {', '.join(sorted(required - segment.keys()))}")
        phase, level = segment.get("phase"), segment.get("payoff_level")
        if not isinstance(phase, str) or phase not in PHASES:
            errors.append(f"{name}: unknown phase {phase!r}")
        if not isinstance(level, str) or level not in {"none", "micro", "primary"}:
            errors.append(f"{name}: invalid payoff_level")
        if phase == "payoff" and level not in ("micro", "primary"):
            warnings.append(f"{name}: payoff has no micro/primary level; review")
        if phase != "payoff" and level != "none":
            warnings.append(f"{name}: payoff level on a non-payoff phase; review")
        if not isinstance(segment.get("hook_mechanism"), str) or segment["hook_mechanism"] not in HOOKS:
            errors.append(f"{name}: invalid hook_mechanism")
        if phase != "hook" and segment.get("hook_mechanism") != "none":
            warnings.append(f"{name}: hook mechanism on a non-hook phase; review")
        loop_id = segment.get("loop_id")
        if loop_id is not None and (type(loop_id) is not int or loop_id < 1):
            errors.append(f"{name}: loop_id must be a positive integer or null")
        if level == "micro" and loop_id is None:
            warnings.append(f"{name}: micro-payoff has no loop_id; review membership")
        if not isinstance(segment.get("evidence"), str) or not segment["evidence"].strip():
            errors.append(f"{name}: missing observable evidence")
        if type(segment.get("uncertain")) is not bool:
            errors.append(f"{name}: uncertain must be boolean")
        elif segment["uncertain"]:
            warnings.append(f"{name}: model marked uncertain")
    if valid_segments != sorted(valid_segments, key=lambda s: (s["start_s"], s["end_s"])):
        warnings.append("Segments are not in time order; original order retained")
    last_end = 0.0
    for segment in sorted(valid_segments, key=lambda s: s["start_s"]):
        if segment["start_s"] < last_end - 0.05:
            warnings.append("Overlapping phase intervals: review coding convention")
        if segment["start_s"] > last_end + 0.25:
            warnings.append(f"Unlabelled interval {last_end:.2f}..{segment['start_s']:.2f}")
        last_end = max(last_end, segment["end_s"])
    if last_end < duration - 0.25:
        warnings.append(f"Unlabelled ending {last_end:.2f}..{duration:.2f}")

    valid_loops = [lp for i, lp in enumerate(loops) if interval(lp, f"loop {i + 1}")]
    ids = [lp.get("loop_id") for lp in valid_loops]
    if any(type(i) is not int or i < 1 for i in ids):
        errors.append("Loops must have positive integer loop_id values")
    elif len(set(ids)) != len(ids):
        errors.append("Loops must have unique loop_id values")
    elif ids != list(range(1, len(valid_loops) + 1)):
        warnings.append("Loop IDs are not sequential in the supplied order; original IDs retained")
    if valid_loops != sorted(valid_loops, key=lambda lp: lp["start_s"]):
        warnings.append("Loops are not in time order; original order retained")
    chronological_loops = sorted(valid_loops, key=lambda lp: lp["start_s"])
    for previous, current in zip(chronological_loops, chronological_loops[1:]):
        if previous["end_s"] > current["start_s"] + 0.05:
            warnings.append("Overlapping loop intervals; review boundaries")
    for index, segment in enumerate(valid_segments, 1):
        loop_id = segment.get("loop_id")
        if loop_id is not None:
            matches = [lp for lp in valid_loops if lp.get("loop_id") == loop_id]
            if not matches:
                warnings.append(f"Segment references missing loop {loop_id}; review membership")
            elif not (matches[0]["start_s"] - 0.05 <= segment["start_s"]
                      and segment["end_s"] <= matches[0]["end_s"] + 0.05):
                warnings.append(f"segment {index} ({segment.get('phase')}, {segment['start_s']}..{segment['end_s']}s)"
                              f" extends outside loop {loop_id} ({matches[0]['start_s']}..{matches[0]['end_s']}s)."
                              " Review the approximate loop boundary or membership; original times retained")
    for loop in valid_loops:
        if not any(s.get("loop_id") == loop.get("loop_id") and s.get("payoff_level") == "micro"
                   for s in valid_segments):
            warnings.append(f"Loop {loop.get('loop_id')} has no explicit micro-payoff; separate payoff timing is optional")
    primary_count = sum(s.get("payoff_level") == "primary" for s in valid_segments)
    primary = primary_count > 0
    structure = annotation.get("structure")
    if structure == "terminal_primary" and (not primary or loops):
        errors.append("terminal_primary requires a primary payoff and no loops")
    if structure == "loops_only" and (not loops or primary):
        errors.append("loops_only requires loops and no primary payoff")
    if structure == "hybrid_loops_to_terminal" and (not loops or not primary):
        errors.append(f"hybrid requires loops and a primary payoff (loop_count={len(loops)},"
                      f" primary_payoff_count={primary_count}). Reassess the structure from the video;"
                      " do not invent a primary payoff merely to support the hybrid label")
    if structure == "none" and (loops or primary):
        errors.append("structure=none cannot contain loops or a primary payoff")
    if not any(s.get("phase") == "hook" for s in valid_segments):
        warnings.append("No hook identified; review rather than invent one")
    return list(dict.fromkeys(errors)), list(dict.fromkeys(warnings))

if __name__ == "__main__":
    catalog_path = Path(__file__).parent / "rq3_catalog_11_24.csv"
    videos = read_manifest(catalog_path)
    for video in videos:
        print(video)
    print(f"Total videos: {len(videos)}")
