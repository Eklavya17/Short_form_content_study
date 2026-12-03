import json
from collections.abc import Iterator
from pathlib import Path

from .catalog import Clip, Loop, Stage, StageLabel, Structure, clip_to_dict

RUN_DIR = Path("annotation_runs/rq3_8b_v14_default_check_O5Qxhn")
OUTPUT = RUN_DIR / "postprocessed_app_catalog.json"
CATALOG_PATH = Path("data/rq3_catalog_11_24.json")


def outside_loops(stage: Stage, loops: tuple[Loop, ...]) -> Iterator[Stage]:
    """Keep the parts of an ordinary phase where loop scoring does not apply."""
    start = stage.start_s
    for loop in loops:
        if loop.end_s <= start:
            continue
        if loop.start_s >= stage.end_s:
            break
        if start < loop.start_s:
            yield Stage(stage.label, start, loop.start_s)
        start = loop.end_s
    if start < stage.end_s:
        yield Stage(stage.label, start, stage.end_s)


def convert_draft(result: dict) -> Clip:
    video, annotation = result["video"], result["annotation"]
    duration = result["media"]["duration_s"]
    segments = [s for s in annotation["segments"] if s["start_s"] < duration]
    primary_candidates = [s for s in segments if s["payoff_level"] == "primary"]
    # Use the latest primary payoff as the terminal payoff candidate.
    primary = max(primary_candidates, key=lambda s: s["start_s"], default=None)
    raw_loops = sorted(
        (loop for loop in annotation["loops"] if loop["start_s"] < duration),
        key=lambda loop: (loop["start_s"], loop["end_s"]),
    )
    review = []
    if len(raw_loops) == 1:
        if primary:
            # primary payoff with a single loop -> propose terminal_primary.
            single_loop_review = (
                "Proposed terminal_primary from a single-loop hybrid. "
                "Confirm whether the original loop has its own outcome."
            )
        else:
            # no primary payoff -> check whether the sole loop contains a micro-payoff.
            loop = raw_loops[0]
            micro_payoffs = [
                segment for segment in segments
                if segment["phase"] == "payoff"
                and segment["payoff_level"] == "micro"
                and segment["loop_id"] == loop["loop_id"]
                and loop["start_s"] <= segment["start_s"] < segment["end_s"] <= loop["end_s"]
            ]
            if len(micro_payoffs) == 1:
                # A sole payoff inside a sole loop might be the ending of one overall story.
                primary = micro_payoffs[0]
                single_loop_review = (
                    "Proposed terminal_primary from the sole timed micro-payoff. "
                    "Confirm that it resolves the overall video and check its onset."
                )
            else:
                # no micro-payoff or primary payoff -> ask whether the single loop is independent or undersplit.
                single_loop_review = (
                    "Confirm whether the single loop represents an independent item or an undersplit sequence."
                )
        review.append(single_loop_review)
        if primary:
            # zero out the loops when a terminal primary payoff is identified.
            raw_loops = []

    # organizing the loops for non-terminal-primary cases.
    loops = tuple(
        Loop(index, loop["start_s"], min(loop["end_s"], duration))
        for index, loop in enumerate(raw_loops, start=1)
    )

    # outputting the structure
    if loops:
        structure = Structure.HYBRID if primary else Structure.LOOPS
    else:
        structure = Structure.STORY

    if len(primary_candidates) > 1:
        review.append("Confirm the primary payoff among multiple candidates.")
    if primary:
        if primary["phase"] != "payoff" or primary["uncertain"]:
            review.append("Confirm the primary payoff label and onset.")
        if primary in primary_candidates and (
            primary["loop_id"] is not None
            or any(loop.start_s <= primary["start_s"] < loop.end_s for loop in loops)
        ):
            # primary candidate is within a loop -> confirm that it resolves a question beyond that loop.
            review.append("Confirm that the primary payoff resolves a question beyond its loop.")

    stages = []
    for segment in segments:
        label = segment["phase"]
        payoff_level = segment["payoff_level"]
        if segment is primary:
            label = "payoff"
        elif payoff_level == "primary" or (
            label == "payoff" and (loops or payoff_level != "micro")
        ):
            # skip any other primary payoff candidates and non-micro payoffs when loops are present.
            continue
        elif label == "payoff":
            # downgrade micro-payoffs to development.
            label = "development"

        stage = Stage(StageLabel(label), segment["start_s"], min(segment["end_s"], duration))
        if len(loops) >= 2 and stage.label not in (StageLabel.HOOK, StageLabel.PAYOFF):
            stages.extend(outside_loops(stage, loops))
        else:
            stages.append(stage)

    return Clip(
        id=video["id"], title=video["title"], url=video["source"], topic=video["category"],
        duration_s=duration, structure=structure,
        stages=tuple(sorted(stages, key=lambda stage: stage.start_s)), loops=loops,
        review=tuple(review),
    )


def convert_run(run_dir: Path, reference_path: Path = CATALOG_PATH) -> dict:
    paths = sorted((run_dir / "results").glob("*.json"))
    manifest = run_dir / "manifest.json"
    # obtain the ids of all the videos (should be 60)
    expected = set(json.loads(manifest.read_text()).get("video_ids", [])) if manifest.is_file() else set()

    clips, unresolved = [], []
    # loading all the jsons
    for path in paths:
        result = json.loads(path.read_text())
        if result["status"] != "draft":
            # adding unresolved videos
            reason = " | ".join(result.get("errors", [])) or "No valid model draft"
            unresolved.append({"id": path.stem, "reason": reason})
            continue

        # convert the draft from the video json
        clip = convert_draft(result)
        clips.append(clip)

    clips.sort(key=lambda clip: (clip.topic, clip.id))
    reference_structures = {
        entry["id"]: entry["structure"]
        for entry in json.loads(reference_path.read_text(encoding="utf-8"))["clips"]
    }

    # returning results + additional matched status for each clip
    return {
        "clips": [
            {**clip_to_dict(clip), "matched": clip.structure.value == reference_structures.get(clip.id)}
            for clip in clips
        ],
        "unresolved": unresolved,
    }

if __name__ == "__main__":
    catalog = convert_run(RUN_DIR, CATALOG_PATH)
    text = json.dumps(catalog, indent=2, ensure_ascii=False, allow_nan=False) + "\n"
    print(text)
    # with OUTPUT.open("x", encoding="utf-8") as handle:
    #     handle.write(text)
    # flagged = sum(bool(clip["review"]) for clip in catalog["clips"])
    # matched = sum(clip["matched"] for clip in catalog["clips"])
    # print(f"Wrote {len(catalog['clips'])} drafts ({matched} matched, {flagged} flagged for review) and "
    #       f"{len(catalog['unresolved'])} unresolved entries to {OUTPUT}")
