import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from vision.config import get_config, require_path
from vision.vision import clip_encode


def main() -> int:
    image_paths = [require_path(path) for path in (get_config("clip_debug", "images", default=[]) or [])]
    if not image_paths:
        print("clip_debug.images is empty")
        return 1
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
