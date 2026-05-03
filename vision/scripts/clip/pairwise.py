import sys
from itertools import combinations
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from vision.vision import clip_encode


IMAGE_DIR = ROOT / "vision" / "img_converted"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def cosine_similarity(a: list[float], b: list[float]) -> float:
    a_arr = np.array(a, dtype=float)
    b_arr = np.array(b, dtype=float)
    return float(np.dot(a_arr, b_arr) / (np.linalg.norm(a_arr) * np.linalg.norm(b_arr)))


def main() -> int:
    if not IMAGE_DIR.exists():
        print(f"Image directory not found: {IMAGE_DIR}")
        return 1

    image_paths = sorted(
        path for path in IMAGE_DIR.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_EXTS
    )

    if len(image_paths) < 2:
        print(f"Need at least 2 images in {IMAGE_DIR}")
        return 1

    print(f"Found {len(image_paths)} images")
    print(f"Total pairs: {len(image_paths) * (len(image_paths) - 1) // 2}")
    print()

    embeddings: dict[Path, list[float]] = {}

    for path in image_paths:
        print(f"Encoding {path.name}...")
        embeddings[path] = clip_encode(str(path))

    print()
    print("Pairwise similarity:")
    print("-" * 80)

    results = []

    for path_a, path_b in combinations(image_paths, 2):
        score = cosine_similarity(embeddings[path_a], embeddings[path_b])
        results.append((score, path_a.name, path_b.name))

    results.sort(reverse=True)

    for score, name_a, name_b in results:
        print(f"{score:.4f}  {name_a}  <->  {name_b}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
