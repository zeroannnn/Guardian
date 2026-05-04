"""Plan A item 1: threshold calibration helper.

Read a CSV of labelled image pairs, compute CLIP cosine + HSV cosine for each,
print histograms of true-match vs false-match scores, and suggest an empirical
threshold that maximises the gap between the two distributions.

CSV format (no header):

    label,image_a,image_b
    same,vision/img/registry/u1_phone.jpg,vision/img/rack/u1_rack.jpg
    same,vision/img/registry/u2_phone.jpg,vision/img/rack/u2_rack.jpg
    diff,vision/img/registry/u1_phone.jpg,vision/img/rack/u3_rack.jpg
    ...

`label` ∈ {same, diff}. Paths are relative to repo root or absolute.

Run from repo root:

    .venv\\Scripts\\python.exe vision/scripts/clip/calibrate_threshold.py pairs.csv

Output:
- Per-pair table (label, clip_cos, hist_cos, fused).
- Summary stats per class (mean ± std, min, max).
- Threshold recommendation: largest CLIP cosine cutoff that keeps a chosen
  recall floor (default 0.85) while minimising false positives.
"""
from __future__ import annotations

import argparse
import csv
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from vision.pipeline import (  # noqa: E402  (path-fixup must come first)
    AMBIGUITY_HI,
    AMBIGUITY_LO,
    FUSE_WEIGHT_CLIP,
    FUSE_WEIGHT_HIST,
    UmbrellaPipeline,
)


def _resolve(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else (ROOT / p)


def _fused(clip_cos: float, hist_cos: float) -> float:
    if clip_cos < AMBIGUITY_LO or clip_cos >= AMBIGUITY_HI:
        return clip_cos
    return round(FUSE_WEIGHT_CLIP * clip_cos + FUSE_WEIGHT_HIST * hist_cos, 4)


def _histogram(values: list[float], bins: int = 10) -> str:
    """Render a tiny ascii histogram for terminal output."""
    if not values:
        return "(no data)"
    lo, hi = min(values), max(values)
    if hi == lo:
        return f"all values = {lo:.4f}"
    edges = [lo + (hi - lo) * i / bins for i in range(bins + 1)]
    counts = [0] * bins
    for v in values:
        idx = min(bins - 1, int((v - lo) / (hi - lo) * bins))
        counts[idx] += 1
    peak = max(counts)
    lines = []
    for i in range(bins):
        bar = "#" * int(counts[i] / peak * 30) if peak else ""
        lines.append(f"  [{edges[i]:.3f}, {edges[i + 1]:.3f})  {bar} ({counts[i]})")
    return "\n".join(lines)


def _suggest_threshold(
    same_scores: list[float],
    diff_scores: list[float],
    recall_floor: float = 0.85,
) -> tuple[float, float, float]:
    """Sweep candidate thresholds in [0, 1], pick highest with recall ≥ floor.

    Returns (threshold, recall, false-positive-rate).
    """
    if not same_scores or not diff_scores:
        return 0.55, 0.0, 0.0

    candidates = sorted(set(round(s, 3) for s in same_scores + diff_scores))
    best = (0.55, 0.0, 1.0)
    for t in candidates:
        tp = sum(1 for s in same_scores if s >= t)
        fp = sum(1 for s in diff_scores if s >= t)
        recall = tp / len(same_scores)
        fpr = fp / len(diff_scores)
        if recall >= recall_floor and fpr < best[2]:
            best = (t, recall, fpr)
    return best


def calibrate(csv_path: Path, recall_floor: float, weights: str | None) -> None:
    pipe = UmbrellaPipeline(yolo_weights=weights)
    rows: list[tuple[str, str, str, float, float, float]] = []
    same_clip: list[float] = []
    diff_clip: list[float] = []
    same_fused: list[float] = []
    diff_fused: list[float] = []

    with csv_path.open("r", encoding="utf-8") as f:
        reader = csv.reader(f)
        for raw in reader:
            row = [c.strip() for c in raw if c.strip()]
            if not row or row[0].startswith("#"):
                continue
            if len(row) < 3:
                print(f"[skip] malformed row: {row}", file=sys.stderr)
                continue
            label, path_a, path_b = row[0], row[1], row[2]
            try:
                reg_a = pipe.register(str(_resolve(path_a)), strict=False)
                reg_b = pipe.register(str(_resolve(path_b)), strict=False)
            except FileNotFoundError as exc:
                print(f"[skip] {exc}", file=sys.stderr)
                continue
            clip_cos = pipe._cosine_sim(reg_a.embedding, reg_b.embedding)
            hist_cos = pipe._hist_cosine(reg_a.hsv_histogram, reg_b.hsv_histogram)
            fused = _fused(clip_cos, hist_cos)
            rows.append((label, path_a, path_b, clip_cos, hist_cos, fused))
            (same_clip if label == "same" else diff_clip).append(clip_cos)
            (same_fused if label == "same" else diff_fused).append(fused)

    print("\n# Per-pair scores")
    print(f"{'label':6} {'clip':>8} {'hsv':>8} {'fused':>8}  pair")
    for label, a, b, c, h, f in sorted(rows, key=lambda r: (r[0], -r[3])):
        print(f"{label:6} {c:>8.4f} {h:>8.4f} {f:>8.4f}  {Path(a).name} <-> {Path(b).name}")

    def _summary(name: str, values: list[float]) -> None:
        if not values:
            print(f"  {name}: (no samples)")
            return
        mean = statistics.mean(values)
        std = statistics.pstdev(values) if len(values) > 1 else 0.0
        print(f"  {name}: n={len(values)} mean={mean:.4f} std={std:.4f} min={min(values):.4f} max={max(values):.4f}")

    print("\n# Summary stats — CLIP cosine")
    _summary("same", same_clip)
    _summary("diff", diff_clip)
    print("\n# Summary stats — fused (CLIP+HSV)")
    _summary("same", same_fused)
    _summary("diff", diff_fused)

    print("\n# CLIP cosine histogram — same pairs")
    print(_histogram(same_clip))
    print("\n# CLIP cosine histogram — diff pairs")
    print(_histogram(diff_clip))

    print("\n# Threshold recommendations (using fused score)")
    for floor in (0.95, 0.90, 0.85, 0.80):
        t, r, fpr = _suggest_threshold(same_fused, diff_fused, recall_floor=floor)
        print(f"  recall≥{floor:.2f}: threshold={t:.3f}  recall={r:.2f}  FPR={fpr:.2f}")

    t, r, fpr = _suggest_threshold(same_fused, diff_fused, recall_floor=recall_floor)
    print(
        f"\n# Recommended VISION_MATCH_THRESHOLD={t:.3f}  "
        f"(recall={r:.2f}, FPR={fpr:.2f}, recall floor={recall_floor:.2f})"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("csv_path", type=Path, help="CSV of label,image_a,image_b rows.")
    parser.add_argument(
        "--recall-floor", type=float, default=0.85,
        help="Minimum recall to enforce when picking the recommended threshold.",
    )
    parser.add_argument(
        "--yolo-weights", type=str, default=None,
        help="Override YOLO weights path; defaults to vision/configs.yaml entry.",
    )
    args = parser.parse_args()
    calibrate(args.csv_path, args.recall_floor, args.yolo_weights)


if __name__ == "__main__":
    main()
