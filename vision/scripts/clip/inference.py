import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from vision.vision import clip_encode


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python vision/scripts/clip/inference.py <image1> [image2]")
        return 1

    image_paths = [Path(path) for path in sys.argv[1:]]
    missing = [path for path in image_paths if not path.exists()]
    if missing:
        print(f"Image not found: {missing[0]}")
        return 1

    try:
        embeddings = [clip_encode(str(path)) for path in image_paths]
    except RuntimeError as exc:
        print(f"CLIP inference failed: {exc}")
        return 2

    for path, embedding in zip(image_paths, embeddings, strict=True):
        preview = ", ".join(f"{value:.4f}" for value in embedding[:4])
        print(f"{path.name}: dim={len(embedding)} [{preview}, ...]")

    if len(embeddings) == 2:
        a = np.array(embeddings[0], dtype=float)
        b = np.array(embeddings[1], dtype=float)
        score = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))
        print(f"similarity={score:.4f}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
