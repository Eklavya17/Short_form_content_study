#!/bin/bash
#SBATCH --job-name=video-annotation
#SBATCH --gres=gpu:1
#SBATCH --cpus-per-task=4
#SBATCH --mem=32G
#SBATCH --time=04:00:00
#SBATCH --output=annotation-%j.log

set -euo pipefail

if (( $# < 2 )); then
    echo "Usage: sbatch video_annotation/resume.sbatch OUTPUT RUN_OPTIONS..." >&2
    exit 2
fi

output=$1
shift

mkdir -p -- "$output"
exec 9>>"$output/.annotation.lock"
if ! flock -n 9; then
    echo "Cannot acquire the annotation lock for $output" >&2
    exit 1
fi

exec python -u -m video_annotation "$@" --output "$output"
