import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from vision.clip.encoder import ClipEncoder
from vision.config import get_config, resolve_path


def ms(seconds: float) -> float:
    return round(seconds * 1000, 2)


def main() -> int:
    images = [resolve_path(path) for path in (get_config("clip_debug", "images", default=[]) or [])]
    images = [path for path in images if path is not None]
    if not images:
        print("clip_debug.images is empty")
        return 1
    missing = [path for path in images if not path.exists()]
    if missing:
        print(f"Image not found: {missing[0]}")
        return 1

    model_config = get_config("clip", "inference", default={}) or {}
    weights_path = resolve_path(model_config.get("weights"))

    start = time.perf_counter()
    encoder = ClipEncoder(
        model_name=model_config["model"],
        pretrained=model_config.get("pretrained", "openai"),
        weights_path=str(weights_path) if weights_path else None,
        device=model_config.get("device", "cpu"),
    )
    print(f"model_load_ms={ms(time.perf_counter() - start)}")

    start = time.perf_counter()
    encoder.encode(str(images[0]))
    print(f"warmup_encode_ms={ms(time.perf_counter() - start)}")

    start = time.perf_counter()
    embeddings = encoder.encode_batch([str(path) for path in images])
    batch_ms = ms(time.perf_counter() - start)
    print(f"batch_encode_ms={batch_ms}")
    print(f"per_image_encode_ms={round(batch_ms / len(images), 2)}")

    matrix = np.array(embeddings, dtype=float)
    start = time.perf_counter()
    similarities = matrix @ matrix.T
    print(f"similarity_matrix_ms={ms(time.perf_counter() - start)}")

    if len(images) == 2:
        print(f"similarity={similarities[0, 1]:.4f}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
