from __future__ import annotations

from pathlib import Path
import math
from typing import Any

from PIL import Image, ImageOps
from ultralytics import YOLO

from vision.config import get_config, resolve_path
from vision.pipeline_models import Detection


RETRY_CONF_FACTOR = 0.5
HIRES_IMGSZ = 1280
MERGED_OVERLAP_THRESHOLD = 0.55
MERGED_CENTER_SEPARATION_RATIO = 0.35
CONTAINMENT_THRESHOLD = 0.9
SMALL_BOX_AREA_RATIO = 0.35
TINY_BOX_AREA_RATIO = 0.05
NEAR_DUPLICATE_OVERLAP_THRESHOLD = 0.78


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
            return ImageOps.exif_transpose(Image.open(path)).convert("RGB")
        return ImageOps.exif_transpose(image).convert("RGB")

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
        return self._postprocess_detections(detections, image.size)

    @staticmethod
    def _area(bbox: tuple[float, float, float, float]) -> float:
        x1, y1, x2, y2 = bbox
        return max(0.0, x2 - x1) * max(0.0, y2 - y1)

    @staticmethod
    def _intersection(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
        ax1, ay1, ax2, ay2 = a
        bx1, by1, bx2, by2 = b
        iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
        ih = max(0.0, min(ay2, by2) - max(ay1, by1))
        return iw * ih

    @classmethod
    def _iou(cls, a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
        inter = cls._intersection(a, b)
        if inter <= 0.0:
            return 0.0
        union = cls._area(a) + cls._area(b) - inter
        return inter / union if union > 0.0 else 0.0

    @classmethod
    def _overlap_over_smaller(
        cls,
        a: tuple[float, float, float, float],
        b: tuple[float, float, float, float],
    ) -> float:
        inter = cls._intersection(a, b)
        if inter <= 0.0:
            return 0.0
        smaller = min(cls._area(a), cls._area(b))
        return inter / smaller if smaller > 0.0 else 0.0

    @staticmethod
    def _center(bbox: tuple[float, float, float, float]) -> tuple[float, float]:
        x1, y1, x2, y2 = bbox
        return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)

    def _is_merged_box(
        self,
        idx: int,
        detections: list[Detection],
        image_size: tuple[int, int],
    ) -> bool:
        candidate = detections[idx]
        candidate_area = self._area(candidate.bbox)
        if candidate_area <= 0.0:
            return False

        peer_centers: list[tuple[float, float]] = []
        for j, other in enumerate(detections):
            if j == idx:
                continue
            overlap = self._overlap_over_smaller(candidate.bbox, other.bbox)
            if overlap < MERGED_OVERLAP_THRESHOLD:
                continue
            other_area = self._area(other.bbox)
            if other_area < candidate_area * 0.45:
                continue
            peer_centers.append(self._center(other.bbox))

        if len(peer_centers) < 2:
            return False

        candidate_width = max(1.0, candidate.bbox[2] - candidate.bbox[0])
        min_separation = MERGED_CENTER_SEPARATION_RATIO * candidate_width
        for i, a in enumerate(peer_centers):
            for b in peer_centers[i + 1:]:
                distance = math.dist(a, b)
                if distance >= min_separation:
                    return True
        return False

    def _postprocess_detections(
        self,
        detections: list[Detection],
        image_size: tuple[int, int],
    ) -> list[Detection]:
        if len(detections) <= 1:
            return detections

        image_area = float(image_size[0] * image_size[1])
        merged_filtered = [
            detection
            for idx, detection in enumerate(detections)
            if not self._is_merged_box(idx, detections, image_size)
        ]

        filtered: list[Detection] = []
        for detection in merged_filtered:
            area = self._area(detection.bbox)
            drop = False

            if image_area > 0.0 and area / image_area < TINY_BOX_AREA_RATIO:
                for kept in filtered:
                    if self._overlap_over_smaller(detection.bbox, kept.bbox) >= CONTAINMENT_THRESHOLD:
                        drop = True
                        break
                if drop:
                    continue

            for kept in filtered:
                overlap = self._overlap_over_smaller(detection.bbox, kept.bbox)
                if overlap >= NEAR_DUPLICATE_OVERLAP_THRESHOLD:
                    drop = True
                    break
                if overlap < CONTAINMENT_THRESHOLD:
                    continue

                kept_area = self._area(kept.bbox)
                smaller_ratio = min(area, kept_area) / max(area, kept_area)
                if smaller_ratio < SMALL_BOX_AREA_RATIO:
                    drop = True
                    break

                if area <= kept_area:
                    drop = True
                    break

            if not drop:
                filtered.append(detection)
        return filtered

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
