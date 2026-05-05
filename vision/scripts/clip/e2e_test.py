#!/usr/bin/env python3
"""Run a local end-to-end smoke test for the GuardianRack vision pipeline."""
from __future__ import annotations

import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from vision.config import get_config
from vision.adapter import identify_image, register_image


def main() -> int:
    img_dir = ROOT / "vision" / "img_converted"
    threshold = get_config("matching", get_config("embedding", "backend", default="clip"), "threshold", default=0.55)

    # Local fixture mapping. These files are not special to the pipeline;
    # they are just convenient examples for a registration + scan demo.

    user_a_phone = str(img_dir / "IMG_7590.jpg")  # BUGCAT umbrella
    user_b_phone = str(img_dir / "IMG_7587.jpg")  # pink umbrella
    pi_scene_1   = str(img_dir / "IMG_7591.jpg")  # BUGCAT in scene
    pi_scene_2   = str(img_dir / "IMG_7585.jpg")  # different scene

    print("=" * 70)
    print("GUARDIANRACK PIPELINE — END-TO-END TEST")
    print("=" * 70)

    # The first adapter call lazily loads YOLO + CLIP.
    t0 = time.time()

    # Register phone photos and store embeddings in an in-memory gallery.
    print("-" * 70)
    print("STAGE 1: REGISTER (phone photos → embeddings)")
    print("-" * 70)

    reg_a = register_image(user_a_phone)
    load_time = time.time() - t0
    print(f"\n  User A (BUGCAT umbrella):")
    print(f"    Detection: {reg_a.detection.model_dump()}")
    print(f"    Fallback:  {reg_a.used_fallback}")
    print(f"    Embedding: {len(reg_a.embedding)}-d")
    print(f"    Latency:   {reg_a.latency_ms:.0f}ms")

    reg_b = register_image(user_b_phone)
    print(f"\n  User B (Pink umbrella):")
    print(f"    Detection: {reg_b.detection.model_dump()}")
    print(f"    Fallback:  {reg_b.used_fallback}")
    print(f"    Embedding: {len(reg_b.embedding)}-d")
    print(f"    Latency:   {reg_b.latency_ms:.0f}ms")

    # In production this gallery is stored in the backend database.
    gallery = {
        "user-A": reg_a.embedding,
        "user-B": reg_b.embedding,
    }

    # Scan Pi scenes and identify detected umbrellas against the gallery.
    print()
    print("-" * 70)
    print("STAGE 2: SCAN & IDENTIFY (Pi scene → detect all → match gallery)")
    print("-" * 70)

    for scene_name, scene_path in [
        ("Pi Scene 1 (should match BUGCAT/User-A)", pi_scene_1),
        ("Pi Scene 2 (different scene)",             pi_scene_2),
    ]:
        print(f"\n  📷 {scene_name}")
        result = identify_image(scene_path, gallery, threshold=threshold)
        print(f"    Detected: {result.num_detected} umbrella(s)")
        print(f"    Latency:  {result.latency_ms:.0f}ms")

        if result.num_detected == 0:
            print("    No umbrellas detected in scene")
            continue

        for match in result.matches:
            print(f"\n    Umbrella #{match.crop_index + 1}:")
            print(f"      BBox: {match.bbox}  conf={match.detection_confidence:.3f}")
            if match.is_match:
                print(f"      MATCH: {match.best_match_id} (score={match.best_match_score:.4f})")
            else:
                print("      No confident match")
            print("      All scores: " + ", ".join(f"{m.id}={m.score:.4f}" for m in match.all_matches))

    # Print a compact latency summary.
    print()
    print("-" * 70)
    print("LATENCY SUMMARY")
    print("-" * 70)
    print(f"  Pipeline load (one-time):   {load_time*1000:>8.0f}ms")
    print(f"  Register (phone photo):     {reg_a.latency_ms:>8.0f}ms  (YOLO + embedding per image)")

    # Re-run scan for clean latency measurement
    t0 = time.time()
    _ = identify_image(pi_scene_1, gallery)
    scan_time = (time.time() - t0) * 1000
    print(f"  Scan+Identify (1 scene):    {scan_time:>8.0f}ms  (YOLO + N×embedding + gallery match)")
    print()
    print("  Breakdown estimate:")
    print(f"    YOLO inference:           ~{75:>5}ms")
    print(f"    Embedding encode/crop:    ~{127:>5}ms")
    print(f"    Gallery match (N users):  ~{1:>5}ms  (just cosine sim, negligible)")
    print(f"    Total for 5 umbrellas:    ~{75 + 127*5:>5}ms")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
