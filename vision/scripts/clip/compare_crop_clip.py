#!/usr/bin/env python3
"""Compare full-image CLIP with YOLO-crop + CLIP on local test images."""
from __future__ import annotations

import glob
import sys
import time
from itertools import combinations
from pathlib import Path

import torch
import torch.nn.functional as F

#
# Allow running this file directly from the repository root or any subdirectory.
#
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from vision.pipeline import UmbrellaPipeline


def main() -> int:
    img_dir = ROOT / "vision" / "img_converted"
    images = sorted(glob.glob(str(img_dir / "*.jpg")))
    names = [Path(p).name for p in images]

    if len(images) < 2:
        print("Need at least 2 images in vision/img_converted/")
        return 1

    print(f"Found {len(images)} images")
    print(f"Total pairs: {len(list(combinations(range(len(images)), 2)))}")
    print()

    # Load models once.
    t0 = time.time()
    pipe = UmbrellaPipeline()
    print(f"Pipeline loaded in {time.time() - t0:.1f}s\n")

    # Detect and encode every image once.
    print("=" * 70)
    print("DETECTION + EMBEDDING REPORT")
    print("=" * 70)

    raw_embeddings: dict[str, list[float]] = {}
    crop_embeddings: dict[str, list[float]] = {}

    for img_path, name in zip(images, names):
        result = pipe.register(img_path)
        crop_embeddings[name] = result.embedding
        raw_embeddings[name] = pipe.clip.encode(img_path)

        if result.used_fallback:
            det_info = "NO DETECTION; encoded full image"
        else:
            assert result.detection is not None
            det = result.detection
            det_info = (
                f"conf={det.confidence:.3f} "
                f"bbox=[{det.bbox[0]:.0f},{det.bbox[1]:.0f},"
                f"{det.bbox[2]:.0f},{det.bbox[3]:.0f}] "
                f"crop={result.crop.size[0]}x{result.crop.size[1]}"
            )
        print(f"  {name:50s} {det_info}")

    # Compare all pairs with both methods.
    print()
    print("=" * 70)
    print("PAIRWISE SIMILARITY COMPARISON")
    print("=" * 70)
    print(f"{'Pair':<55s} {'Raw CLIP':>10s} {'Pipeline':>10s} {'Δ':>8s}")
    print("-" * 85)


    raw_pairs: list[tuple[str, float]] = []
    pipe_pairs: list[tuple[str, float]] = []

    for i, j in combinations(range(len(names)), 2):
        name_a, name_b = names[i], names[j]
        label = f"{name_a[:22]:22s} <-> {name_b[:22]:22s}"

        # Raw CLIP similarity
        emb_a = torch.tensor(raw_embeddings[name_a])
        emb_b = torch.tensor(raw_embeddings[name_b])
        raw_sim = float(F.cosine_similarity(emb_a, emb_b, dim=0))

        # Pipeline similarity
        emb_a_pipe = torch.tensor(crop_embeddings[name_a])
        emb_b_pipe = torch.tensor(crop_embeddings[name_b])
        pipe_sim = float(F.cosine_similarity(emb_a_pipe, emb_b_pipe, dim=0))

        delta = pipe_sim - raw_sim

        raw_pairs.append((label, raw_sim))
        pipe_pairs.append((label, pipe_sim))

        print(f"  {label:<55s} {raw_sim:>8.4f}   {pipe_sim:>8.4f}   {delta:>+7.4f}")

    # Summarize the known same/different umbrella separation.
    print()
    print("=" * 70)
    print("SUMMARY")
    print("=" * 70)

    # Known same-umbrella pairs (hardcoded for these test images)
    same_pairs = {
        "IMG_7585.jpg <-> IMG_7586.jpg",
        "IMG_7585.jpg <-> IMG_7587.jpg",
        "IMG_7586.jpg <-> IMG_7587.jpg",
        "IMG_7590.jpg <-> IMG_7591.jpg",
    }

    for method, pairs in [("Raw CLIP", raw_pairs), ("Pipeline", pipe_pairs)]:
        same_scores = []
        diff_scores = []
        for lbl, s in pairs:
            is_same = False
            for sp in same_pairs:
                parts = sp.split(" <-> ")
                if parts[0][:8] in lbl and parts[1][:8] in lbl:
                    is_same = True
                    break
            if is_same:
                same_scores.append(s)
            else:
                diff_scores.append(s)

        if same_scores and diff_scores:
            same_min = min(same_scores)
            diff_max = max(diff_scores)
            gap = same_min - diff_max
            print(f"\n  [{method}]")
            print(f"    Same-umbrella range : {min(same_scores):.4f} ~ {max(same_scores):.4f}")
            print(f"    Diff-umbrella max   : {diff_max:.4f}")
            print(f"    GAP (same_min - diff_max): {gap:+.4f}  "
                  f"{'✅ SEPARABLE' if gap > 0 else '❌ OVERLAPPING'}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
