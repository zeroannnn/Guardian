import sys
import time
from pathlib import Path

import numpy as np
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))

from vision.clip.encoder import ClipEncoder


def ms(seconds: float) -> float:
    return round(seconds * 1000, 2)


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python vision/scripts/clip/benchmark.py <image1> [image2 ...]")
        return 1

    images = [Path(path) for path in sys.argv[1:]]
    missing = [path for path in images if not path.exists()]
    if missing:
        print(f"Image not found: {missing[0]}")
        return 1

    config = yaml.safe_load((ROOT / "vision/configs.yaml").read_text(encoding="utf-8"))["clip"]["inference"]
    weights = config.get("weights")
    weights_path = str(ROOT / weights) if weights else None

    start = time.perf_counter()
    encoder = ClipEncoder(
        model_name=config["model"],
        pretrained=config.get("pretrained", "openai"),
        weights_path=weights_path,
        device=config.get("device", "cpu"),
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
