from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image
from ultralytics import YOLO

from vision.config import get_config, resolve_path
from vision.pipeline_models import Detection


RETRY_CONF_FACTOR = 0.5
HIRES_IMGSZ = 1280


class YoloDetector:
    def __init__(
        self,
        weights: str | None = None,
        conf: float | None = None,
        imgsz: int | None = None,
        crop_padding: float = 0.10,
    ) -> None:
        model_path = resolve_path(weights or get_config("yolo", "inference", "model"))
        if model_path is None or not model_path.exists():
            raise FileNotFoundError(f"YOLO weights not found: {model_path}")
        self.model = YOLO(str(model_path))
        self.weights_path = str(model_path)
        self.conf = float(conf if conf is not None else get_config("yolo", "inference", "conf", default=0.20))
        self.imgsz = int(imgsz if imgsz is not None else get_config("yolo", "inference", "imgsz", default=640))
        self.crop_padding = crop_padding

    def load_image(self, image: str | Image.Image) -> Image.Image:
        if isinstance(image, str):
            path = Path(image)
            if not path.exists():
                raise FileNotFoundError(f"Image not found: {path}")
            return Image.open(path).convert("RGB")
        return image.convert("RGB")

    def crop_with_padding(self, image: Image.Image, bbox: tuple[float, float, float, float]) -> Image.Image:
        w, h = image.size
        x1, y1, x2, y2 = bbox
        bw, bh = x2 - x1, y2 - y1
        pad_x = bw * self.crop_padding
        pad_y = bh * self.crop_padding
        return image.crop((
            max(0, int(x1 - pad_x)),
            max(0, int(y1 - pad_y)),
            min(w, int(x2 + pad_x)),
            min(h, int(y2 + pad_y)),
        ))

    def detect_all(
        self,
        image: Image.Image,
        conf: float | None = None,
        imgsz: int | None = None,
        augment: bool = False,
    ) -> list[Detection]:
        kwargs: dict[str, Any] = {
            "source": image,
            "conf": conf if conf is not None else self.conf,
            "imgsz": imgsz if imgsz is not None else self.imgsz,
            "verbose": False,
        }
        if augment:
            kwargs["augment"] = True
        results = self.model.predict(**kwargs)
        detections: list[Detection] = []
        for result in results:
            if result.boxes is None or len(result.boxes) == 0:
                continue
            for box in result.boxes:
                detections.append(Detection(
                    bbox=tuple(float(v) for v in box.xyxy[0]),
                    confidence=float(box.conf[0]),
                    class_id=int(box.cls[0]),
                ))
        detections.sort(key=lambda item: item.confidence, reverse=True)
        return detections

    def detect_for_register(self, image: Image.Image) -> list[Detection]:
        detections = self.detect_all(image)
        if detections:
            return detections
        detections = self.detect_all(image, imgsz=HIRES_IMGSZ, augment=True)
        if detections:
            return detections
        retry_conf = max(0.05, self.conf * RETRY_CONF_FACTOR)
        return self.detect_all(image, conf=retry_conf, imgsz=HIRES_IMGSZ, augment=True)

    def detect_for_scan(self, image: Image.Image) -> list[Detection]:
        """3-stage retry for scan/identify, matching register-time escalation.

        Empirically the half-conf third stage is necessary for the hardest
        cases (folded-black-umbrella under poor light) — IMG_2809-style
        shots register fine via stage 3 but fail at stage 2 (conf<0.20 even
        at imgsz=1280+aug). Without this, register/scan see different
        domains and same-photo round-trips silently fail with similarity=0.

        FP risk on busy production scenes is real but bounded: with the DINO
        backend (default) inter-class cosine compresses to ~0, so any
        hallucinated bbox produces an embedding that doesn't match any
        registered umbrella above threshold (0.6). The cost is identify
        latency on cluttered scenes (~5-7s instead of ~3.5s on CPU).
        """
        return self.detect_for_register(image)
