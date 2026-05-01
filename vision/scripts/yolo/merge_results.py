#!/usr/bin/env python3
"""Merge YOLO results.csv files and redraw a YOLO-like results.png."""

import csv
import os
import sys
from pathlib import Path

os.environ.setdefault("MPLCONFIGDIR", "/tmp/matplotlib")
Path(os.environ["MPLCONFIGDIR"]).mkdir(parents=True, exist_ok=True)

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt


PLOTS = [
    "train/box_loss",
    "train/cls_loss",
    "train/dfl_loss",
    "metrics/precision(B)",
    "metrics/recall(B)",
    "metrics/mAP50(B)",
    "metrics/mAP50-95(B)",
    "val/box_loss",
    "val/cls_loss",
    "val/dfl_loss",
]


def read_rows(path: Path, offset: int) -> tuple[list[str], list[dict[str, str]]]:
    with path.open(newline="", encoding="utf-8") as file:
        reader = csv.DictReader(file)
        fieldnames = [name.strip() for name in (reader.fieldnames or [])]
        rows = [{key.strip(): value for key, value in row.items()} for row in reader]

    for row in rows:
        epoch = int(float(row["epoch"]))
        if offset and epoch <= offset:
            epoch += offset
        row["epoch"] = str(epoch)
    return fieldnames, rows


def merge(paths: list[Path]) -> tuple[list[str], list[dict[str, str]]]:
    fieldnames: list[str] = []
    merged: dict[int, dict[str, str]] = {}
    offset = 0

    for path in paths:
        fieldnames, rows = read_rows(path, offset)
        for row in rows:
            merged[int(row["epoch"])] = row
        offset = max(merged) if merged else 0

    return fieldnames, [merged[epoch] for epoch in sorted(merged)]


def as_float(row: dict[str, str], key: str) -> float | None:
    try:
        return float(row[key])
    except (KeyError, TypeError, ValueError):
        return None


def plot(rows: list[dict[str, str]], output: Path) -> None:
    epochs = [int(row["epoch"]) for row in rows]
    fig, axes = plt.subplots(2, 5, figsize=(15, 6))

    for ax, key in zip(axes.ravel(), PLOTS):
        values = [as_float(row, key) for row in rows]
        if all(value is None for value in values):
            ax.axis("off")
            continue
        ax.plot(epochs, values, marker=".", linewidth=1.5)
        ax.set_title(key)
        ax.set_xlabel("epoch")
        ax.grid(True, alpha=0.3)

    fig.tight_layout()
    fig.savefig(output, dpi=200)
    plt.close(fig)


def main() -> int:
    if len(sys.argv) < 4:
        print("Usage: python vision/scripts/yolo/merge_results.py OUT_DIR OLD/results.csv NEW/results.csv [...]", file=sys.stderr)
        return 2

    out_dir = Path(sys.argv[1])
    out_dir.mkdir(parents=True, exist_ok=True)
    fieldnames, rows = merge([Path(path) for path in sys.argv[2:]])

    with (out_dir / "results.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    plot(rows, out_dir / "results.png")
    print(f"Wrote {out_dir / 'results.csv'}")
    print(f"Wrote {out_dir / 'results.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
