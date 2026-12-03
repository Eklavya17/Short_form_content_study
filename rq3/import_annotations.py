import argparse
import csv
import json
import math
import re
from collections import Counter
from pathlib import Path
from typing import NamedTuple

from rq3.catalog import (CATALOG_PATH, Clip, Loop, Stage, StageLabel, Structure,
                         clip_to_dict)

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SOURCE = ROOT / 'annotations_11_14.csv'
DASHES = str.maketrans({'–': '-', '—': '-'})

class AnnotationPhase(NamedTuple):
    start_s: float
    end_s: float
    label: str
    payoff_level: str

class AnnotationLoop(NamedTuple):
    index: int
    start_s: float
    end_s: float

def _time_range(text):
    start, end = text.strip().removesuffix('s').translate(DASHES).split('-')
    return float(start), float(end)

def parse_row(row):
    text = row['annotation_timeline']
    phases = []
    # A few cells put two phase entries on one line; separate them first.
    phase_text = re.sub(r'(-?[\d.]+\s*[–—-]\s*[\d.]+\s*s)\s*\|', r'\n\1 |', text)
    for line in phase_text.splitlines():
        if '|' not in line:
            continue
        times, label, *details = [part.strip() for part in line.split('|')]
        tags = {}
        for detail in details:
            key, separator, value = detail.partition('=')
            if separator:
                tags[key.strip()] = value.strip()
        start, end = _time_range(times)
        phases.append(AnnotationPhase(start, end, label.lower(), tags.get('payoff', 'none')))
    loop_text = row['manual_adjusted_annotation'].strip() or text
    loops = []
    for line in loop_text.splitlines():
        if not line.strip().lower().startswith('loop '):
            continue
        name, times = line.split(':', 1)
        start, end = _time_range(times)
        loops.append(AnnotationLoop(int(name.split()[1]), start, end))
    if text.strip() and not phases and not loops:
        raise ValueError(f"Nonempty unparsed timeline: {row['title']}")
    if row['manual_adjusted_annotation'].strip() and not loops:
        raise ValueError(f"Nonempty unparsed loop column: {row['title']}")
    return phases, loops


def _rounded_end(end_s, duration):
    return duration if 0 < end_s - duration <= .1 else end_s


def _convert_stages(phases, structure, duration, video_id):
    primary_candidates = [phase for phase in phases if phase.payoff_level == 'primary']
    chosen = max(primary_candidates, key=lambda phase: phase.start_s, default=None)
    stages = []
    for phase in phases:
        label = phase.label
        if phase.payoff_level == 'primary':
            if phase != chosen:
                continue
            label = 'payoff'
        elif label == 'payoff':
            # Match the existing builder: local micro-payoffs are represented by loop ends.
            continue
        stages.append(Stage(StageLabel(label), phase.start_s, _rounded_end(phase.end_s, duration)))
    if chosen is None and structure is Structure.HYBRID:
        stages.append(Stage(StageLabel.PAYOFF, max(0, duration - 5), duration))
    if chosen is None and structure is Structure.STORY:
        raise ValueError(f'{video_id}: terminal annotation has no explicit primary payoff')
    if chosen is not None and structure is Structure.LOOPS:
        raise ValueError(f'{video_id}: loop-only annotation contains a primary payoff')
    if any(stage.end_s <= stage.start_s for stage in stages):
        raise ValueError(f'{video_id}: rounding to media duration would create an invalid interval')
    return tuple(sorted(stages, key=lambda stage: stage.start_s))


def _convert_loops(raw_loops, structure, duration, video_id):
    ordered = sorted(raw_loops, key=lambda loop: (loop.start_s, loop.end_s))
    loops = tuple(Loop(index, loop.start_s, _rounded_end(loop.end_s, duration))
                  for index, loop in enumerate(ordered, 1))
    if any(loop.end_s <= loop.start_s for loop in loops):
        raise ValueError(f'{video_id}: rounding to media duration would create an invalid interval')
    if structure is Structure.STORY and loops:
        raise ValueError(f'{video_id}: terminal annotation has explicit loop intervals')
    return loops


def _video_id(row):
    return row['video_url'].rstrip('/').split('/')[-1]


def convert_row(row, media):
    # load phases from 'annoatation_timeline' column and raw loops from 'manual_adjusted_timeline' column
    phases, raw_loops = parse_row(row)
    if not raw_loops:
        for index, phase in enumerate(phases):
            if phase.label == 'payoff' and phase.payoff_level == 'micro':
                phases[index] = phase._replace(label='development')

    vid = _video_id(row)
    intervals = [*phases, *raw_loops]   # concatenate them

    # verification
    for interval in intervals:
        if interval.start_s < 0 or interval.end_s <= interval.start_s:
            raise ValueError(f'{vid}: invalid interval {interval.start_s}..{interval.end_s}')

    # last interval end time among all phases and loops
    latest = max((interval.end_s for interval in intervals), default=0)
    duration = float(media['duration_s'])   # convert media duration to float

    if not math.isfinite(duration) or duration <= 0:
        raise ValueError(f'{vid}: duration must be positive')
    structure = Structure(row['annotation_structure'])
    # obtaining times and intervals for stages and loops
    stages = _convert_stages(phases, structure, duration, vid)
    loops = _convert_loops(raw_loops, structure, duration, vid)

    return Clip(
        id=vid, title=row['title'], url=media['url'].strip(), topic=row['topic_category'],
        duration_s=duration, structure=structure, stages=stages, loops=loops,
        faststart=media.get('faststart'),
    )


def build_selected(csv_path, selection_path, media_path):
    print(f"csv_path: {csv_path}, selection_path: {selection_path}, media_path: {media_path}")

    # loading both selection and media manifest
    selection = json.loads(Path(selection_path).read_text())
    media = json.loads(Path(media_path).read_text())['clips']

    # reading the annotations
    with Path(csv_path).open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f, strict=True))
    if any(None in r or any(v is None for v in r.values()) for r in rows):
        raise ValueError('Inconsistent CSV column count')

    # obtain the selected video IDs (60 expected)
    selected_ids = set(selection['video_ids'])
    rows = [row for row in rows if _video_id(row) in selected_ids]
    if {_video_id(row) for row in rows} != selected_ids or len(rows) != len(selected_ids):
        raise ValueError('Each selected video must appear exactly once in the CSV')

    # returning the clips
    clips = [convert_row(row, media[_video_id(row)]) for row in rows]

    # more verification
    actual = Counter(c.topic for c in clips)
    expected = {t: selection['videos_per_category'] for t in selection['categories']}
    if actual != expected:
        raise ValueError(f'Selection/category counts differ: {dict(actual)} != {expected}')
        
    return clips

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv', type=Path, default=DEFAULT_SOURCE)
    parser.add_argument('--selection', type=Path, default=ROOT/'data/rq3_selection.json')
    parser.add_argument('--media-manifest', type=Path, default=ROOT/'data/rq3_media.json')
    parser.add_argument('--out', type=Path, default=CATALOG_PATH)
    args = parser.parse_args()
    clips = build_selected(args.csv, args.selection, args.media_manifest)

    payload = {'clips': [clip_to_dict(c) for c in sorted(clips, key=lambda c: (c.topic,c.id))]}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(payload, indent=2, ensure_ascii=False)+'\n', encoding='utf-8')
    print(f'Wrote {len(clips)} clips to {args.out}')
