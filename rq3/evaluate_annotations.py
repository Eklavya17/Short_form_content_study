import csv
import json
from collections import Counter
from pathlib import Path
from statistics import mean, stdev

# Custom Imports
from .catalog import Clip, Structure, clip_from_dict
from .import_annotations import DEFAULT_SOURCE, parse_row

Interval = tuple[float, float]

# path to the new annotations & source (GT) annotations
RUN_DIR = Path("annotation_runs/rq3_8b_v14_default_check_O5Qxhn")
CATALOG_PATH = RUN_DIR / "postprocessed_app_catalog.json"
DEFAULT_SOURCE = Path('annotations_11_14.csv')

def temporal_iou(reference: Interval, prediction: Interval) -> float:
    """IOU calculation"""
    overlap = min(reference[1], prediction[1]) - max(reference[0], prediction[0])
    if overlap <= 0:
        return 0.0
    union = max(reference[1], prediction[1]) - min(reference[0], prediction[0])
    return overlap / union

def loop_overlap(reference: list[Interval], prediction: list[Interval]) -> float:
    """Average IoU for nonempty loop lists paired by chronological position."""
    return mean(
        temporal_iou(expected, predicted)
        for expected, predicted in zip(sorted(reference), sorted(prediction), strict=True)
    )

def timing_scores(clips: list[Clip], references: dict[str, dict[str, str]]) -> dict:
    scores = []
    for clip in clips:
        _, reference_loops = parse_row(references[clip.id])
        if not reference_loops or len(reference_loops) != len(clip.loops):
            continue

        ref_loops = [(loop.start_s, loop.end_s) for loop in reference_loops]
        clip_loops = [(loop.start_s, loop.end_s) for loop in clip.loops]
        scores.append(loop_overlap(ref_loops, clip_loops))

    return {
        "n": len(scores),
        "mean": round(mean(scores), 4) if scores else None,
        "std": round(stdev(scores), 4) if len(scores) >= 2 else None,
    }

def evaluate_annotations(catalog_path: Path, reference_path: Path) -> dict:
    catalog = json.loads(catalog_path.read_text())
    # map from id -> Clip object
    predictions = {entry["id"]: clip_from_dict(entry) for entry in catalog["clips"]}
    selected = predictions.keys() | {entry["id"] for entry in catalog["unresolved"]}

    # each row contains columns in the annotations_11_14.csv
    with reference_path.open(newline="", encoding="utf-8-sig") as handle:
        references = {row["video_url"].rstrip("/").rsplit("/", 1)[-1]: row for row in csv.DictReader(handle)}

    reference_labels = {i: Structure(references[i]["annotation_structure"]) for i in selected}
    loop_iou = {}
    confusion_matrix = {}
    for structure in Structure:
        ids = sorted(i for i, label in reference_labels.items() if label == structure)
        confusion_matrix[structure.value] = Counter(
            predictions[i].structure.value if i in predictions else "unresolved" for i in ids
        )

        if structure in (Structure.LOOPS, Structure.HYBRID):
            correct = [predictions[i] for i in ids if i in predictions and predictions[i].structure == structure]
            loop_iou[structure.value] = timing_scores(correct, references)

    return {"confusion_matrix": confusion_matrix, "loop_iou": loop_iou}

def print_report(report: dict) -> None:
    labels = {Structure.LOOPS.value: "L", Structure.HYBRID.value: "H", Structure.STORY.value: "T"}
    columns = (*labels, "unresolved")
    matrix = report["confusion_matrix"]
    row_format = "{:<18}{:>11}{:>9}{:>18}"
    print("Confusion matrix (rows = reference, columns = prediction)")
    print(row_format.format("Reference", *labels.values(), "Unresolved"))
    for structure, title in labels.items():
        counts = [matrix[structure][column] for column in columns]
        print(row_format.format(title, *counts))

    print("\nLoop IoU on correctly labeled clips with matching loop counts")
    loop_row = "{:<18}{:>11}{:>9}{:>18}"
    scores = report["loop_iou"][Structure.LOOPS.value]
    print(f"Structure: {labels[Structure.LOOPS.value]}, Mean: {scores['mean']}, Std: {scores['std']}, n: {scores['n']}")

if __name__ == "__main__":
    evaluated_annotations = evaluate_annotations(CATALOG_PATH, DEFAULT_SOURCE)
    print_report(evaluated_annotations)
