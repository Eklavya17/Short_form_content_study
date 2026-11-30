"""CSV exports for manual annotation review."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from .media import write_json
from .schema import validate


def _write_csv(path: Path, rows: list[dict], columns: list[str]) -> None:
    temporary = path.with_suffix(".csv.tmp")
    with temporary.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    temporary.replace(path)


def export(output: Path) -> dict:
    """Revalidate all drafts, including manually edited JSON, before emitting CSVs."""
    videos, phases, loops, issues = [], [], [], []
    total, failed = 0, 0
    for path in sorted((output / "results").glob("*.json")):
        result = json.loads(path.read_text())
        total += 1
        video, annotation = result["video"], result.get("annotation")
        errors, warnings = result.get("errors", []), result.get("warnings", [])
        if annotation is not None:
            errors, checks = validate(annotation, result["media"]["duration_s"])
            warnings = list(dict.fromkeys(warnings + checks))
        for level, messages in (("error", errors), ("warning", warnings)):
            issues.extend({"video_id": video["id"], "level": level, "message": message} for message in messages)
        if annotation is None or errors:
            failed += 1
            continue
        approved = (result.get("review", {}).get("approved") is True
                    and bool(result.get("review", {}).get("reviewer", "").strip()))
        common = {"video_id": video["id"], "category": video["category"],
                  "review_status": "reviewed" if approved else "unreviewed"}
        phases.extend({**common, **segment} for segment in annotation["segments"])
        loops.extend({**common, **loop} for loop in annotation["loops"])
        descriptions = []
        for segment in annotation["segments"]:
            tag = f" [{segment['payoff_level']}]" if segment["phase"] == "payoff" else ""
            loop = f" (loop {segment['loop_id']})" if segment["loop_id"] is not None else ""
            descriptions.append(f"{segment['phase'].upper()}{tag} ({segment['start_s']:.3f}s–{segment['end_s']:.3f}s)"
                                f"{loop}: {segment['evidence']}")
        videos.append({**video["metadata"], **common, "source": video["source"], "title": video["title"],
                       "duration_s": result["media"]["duration_s"], "structure": annotation["structure"],
                       "summary": annotation["summary"], "Annotation": "; ".join(descriptions),
                       "phases_json": json.dumps(annotation["segments"], ensure_ascii=False),
                       "loops_json": json.dumps(annotation["loops"], ensure_ascii=False),
                       "warnings": "; ".join(warnings)})
    output.mkdir(parents=True, exist_ok=True)
    _write_csv(output / "videos.csv", videos, list(dict.fromkeys(
        ["video_id", "category", "title", "source", "duration_s", "structure", "summary", "review_status",
         "Annotation", "phases_json", "loops_json", "warnings"] + [k for row in videos for k in row])))
    _write_csv(output / "phases.csv", phases, ["video_id", "category", "review_status", "start_s", "end_s", "phase",
                                             "payoff_level", "loop_id", "hook_mechanism", "evidence", "uncertain"])
    _write_csv(output / "loops.csv", loops, ["video_id", "category", "review_status", "loop_id", "start_s", "end_s"])
    _write_csv(output / "issues.csv", issues, ["video_id", "level", "message"])
    summary = {"total_results": total, "failed_videos": failed, "exported_videos": len(videos),
               "phases": len(phases), "loops": len(loops), "issues": len(issues)}
    write_json(output / "summary.json", summary)
    print(json.dumps(summary), flush=True)
    return summary
