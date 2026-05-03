"""Umbrella detection and matching pipeline.

The pipeline is intentionally small:

- register: phone image -> one umbrella embedding
- scan: Pi scene image -> detected umbrella embeddings
- identify: Pi scene image + registered gallery -> ranked matches
- SceneTracker: lightweight frame-to-frame added/removed tracking

Backend code should not depend on this module directly. Use a thin adapter
that converts these dataclasses into JSON-safe dictionaries.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F
import yaml
from PIL import Image
from ultralytics import YOLO

from vision.clip.encoder import ClipEncoder

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "vision/configs.yaml"


# Data models

@dataclass
class Detection:
    """A single YOLO detection result."""
    bbox: tuple[float, float, float, float]   # (x1, y1, x2, y2)
    confidence: float
    class_id: int


@dataclass
class RegisterResult:
    """Result of registering one umbrella from a phone photo."""
    detection: Detection | None               # None when using fallback
    crop: Image.Image                          # cropped umbrella region
    embedding: list[float]                     # CLIP 512-d embedding
    used_fallback: bool = False                # True if YOLO missed
    latency_ms: float = 0.0                    # total processing time


@dataclass
class ScannedUmbrella:
    """One detected umbrella in a Pi scene, with match results."""
    detection: Detection
    crop: Image.Image
    embedding: list[float]
    # Match results (populated by scan_and_identify)
    best_match_id: str | None = None
    best_match_score: float = 0.0
    all_matches: list[tuple[str, float]] = field(default_factory=list)


@dataclass
class ScanResult:
    """Full result of scanning a Pi scene."""
    umbrellas: list[ScannedUmbrella]           # all detected umbrellas
    num_detected: int = 0
    latency_ms: float = 0.0                    # total processing time


@dataclass
class TrackedUmbrella:
    """An umbrella being tracked across frames."""
    track_id: int                              # stable ID across frames
    detection: Detection
    embedding: list[float]
    matched_user_id: str | None = None
    matched_score: float = 0.0
    frames_seen: int = 1                       # how many consecutive frames


@dataclass
class FrameDiff:
    """Difference between current and previous frame."""
    added: list[TrackedUmbrella]               # newly appeared
    removed: list[TrackedUmbrella]             # disappeared
    persisted: list[TrackedUmbrella]           # still present
    all_current: list[TrackedUmbrella]         # everything in current frame
    frame_number: int = 0
    latency_ms: float = 0.0


# Pipeline

class UmbrellaPipeline:
    """Run YOLO detection, crop umbrellas, and encode crops with CLIP."""

    def __init__(
        self,
        yolo_weights: str | None = None,
        clip_model: str | None = None,
        clip_pretrained: str | None = None,
        device: str = "cpu",
        yolo_conf: float = 0.20,
        crop_padding: float = 0.10,
    ) -> None:
        config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))

        # --- YOLO ---
        if yolo_weights is None:
            yolo_cfg = config["yolo"]["inference"]
            weights_path = Path(yolo_cfg["model"])
            if not weights_path.is_absolute():
                weights_path = ROOT / weights_path
        else:
            weights_path = Path(yolo_weights)
        if not weights_path.exists():
            raise FileNotFoundError(f"YOLO weights not found: {weights_path}")
        self.yolo = YOLO(str(weights_path))
        self.yolo_conf = yolo_conf

        # --- CLIP ---
        clip_cfg = config.get("clip", {}).get("inference", {})
        clip_weights = clip_cfg.get("weights")
        clip_weights_path = str(ROOT / clip_weights) if clip_weights else None
        self.clip = ClipEncoder(
            model_name=clip_model or clip_cfg.get("model", "ViT-B-32"),
            pretrained=clip_pretrained or clip_cfg.get("pretrained", "openai"),
            weights_path=clip_weights_path,
            device=device,
        )
        self.device = device
        self.crop_padding = crop_padding

    # Internal helpers

    def _load_image(self, image: str | Image.Image) -> Image.Image:
        if isinstance(image, str):
            path = Path(image)
            if not path.exists():
                raise FileNotFoundError(f"Image not found: {path}")
            return Image.open(path).convert("RGB")
        return image.convert("RGB")

    def _crop_with_padding(
        self, image: Image.Image, bbox: tuple[float, float, float, float]
    ) -> Image.Image:
        """Crop bbox from *image* with fractional padding."""
        w, h = image.size
        x1, y1, x2, y2 = bbox
        bw, bh = x2 - x1, y2 - y1
        pad_x = bw * self.crop_padding
        pad_y = bh * self.crop_padding
        crop_box = (
            max(0, int(x1 - pad_x)),
            max(0, int(y1 - pad_y)),
            min(w, int(x2 + pad_x)),
            min(h, int(y2 + pad_y)),
        )
        return image.crop(crop_box)

    def _detect_all(self, image: Image.Image) -> list[Detection]:
        """Run YOLO and return all detections sorted by confidence."""
        results = self.yolo.predict(source=image, conf=self.yolo_conf, verbose=False)
        detections: list[Detection] = []
        for result in results:
            if result.boxes is None or len(result.boxes) == 0:
                continue
            for box in result.boxes:
                xyxy = tuple(float(v) for v in box.xyxy[0])
                detections.append(Detection(
                    bbox=xyxy,  # type: ignore[arg-type]
                    confidence=float(box.conf[0]),
                    class_id=int(box.cls[0]),
                ))
        detections.sort(key=lambda d: d.confidence, reverse=True)
        return detections

    @staticmethod
    def _cosine_sim(emb_a: list[float], emb_b: list[float]) -> float:
        a = torch.tensor(emb_a)
        b = torch.tensor(emb_b)
        return round(float(F.cosine_similarity(a, b, dim=0)), 4)

    def register(self, image: str | Image.Image) -> RegisterResult:
        """Return one embedding for a user's registration photo.

        If YOLO misses the umbrella, the full image is encoded as a fallback.
        This is useful for close-up phone photos where the umbrella fills the
        frame and the detector may not produce a bounding box.
        """
        t0 = time.time()
        pil = self._load_image(image)
        detections = self._detect_all(pil)

        if detections:
            best = detections[0]
            crop = self._crop_with_padding(pil, best.bbox)
            embedding = self.clip.encode(crop)
            result = RegisterResult(
                detection=best, crop=crop, embedding=embedding,
                used_fallback=False,
            )
        else:
            # Fallback: assume the full image IS the umbrella close-up
            embedding = self.clip.encode(pil)
            result = RegisterResult(
                detection=None, crop=pil, embedding=embedding,
                used_fallback=True,
            )

        result.latency_ms = round((time.time() - t0) * 1000, 1)
        return result

    def scan(self, image: str | Image.Image) -> ScanResult:
        """Detect and embed all umbrellas in a Pi scene image."""
        t0 = time.time()
        pil = self._load_image(image)
        detections = self._detect_all(pil)

        umbrellas: list[ScannedUmbrella] = []
        for det in detections:
            crop = self._crop_with_padding(pil, det.bbox)
            embedding = self.clip.encode(crop)
            umbrellas.append(ScannedUmbrella(
                detection=det, crop=crop, embedding=embedding,
            ))

        return ScanResult(
            umbrellas=umbrellas,
            num_detected=len(umbrellas),
            latency_ms=round((time.time() - t0) * 1000, 1),
        )

    def scan_and_identify(
        self,
        image: str | Image.Image,
        gallery: dict[str, list[float]],
        threshold: float = 0.75,
    ) -> ScanResult:
        """Scan a Pi scene and rank each crop against registered embeddings."""
        result = self.scan(image)

        for umbrella in result.umbrellas:
            matches: list[tuple[str, float]] = []
            for uid, ref_emb in gallery.items():
                sim = self._cosine_sim(umbrella.embedding, ref_emb)
                matches.append((uid, sim))

            matches.sort(key=lambda x: x[1], reverse=True)
            umbrella.all_matches = matches

            if matches and matches[0][1] >= threshold:
                umbrella.best_match_id = matches[0][0]
                umbrella.best_match_score = matches[0][1]

        return result

    def compare(
        self,
        image_a: str | Image.Image,
        image_b: str | Image.Image,
    ) -> float:
        """Compare two single-umbrella images after YOLO-crop + CLIP encode."""
        reg_a = self.register(image_a)
        reg_b = self.register(image_b)
        return self._cosine_sim(reg_a.embedding, reg_b.embedding)


# Scene tracking

def _iou(box_a: tuple[float, ...], box_b: tuple[float, ...]) -> float:
    """Compute IoU between two (x1, y1, x2, y2) bounding boxes."""
    x1 = max(box_a[0], box_b[0])
    y1 = max(box_a[1], box_b[1])
    x2 = min(box_a[2], box_b[2])
    y2 = min(box_a[3], box_b[3])
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    area_a = (box_a[2] - box_a[0]) * (box_a[3] - box_a[1])
    area_b = (box_b[2] - box_b[0]) * (box_b[3] - box_b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


class SceneTracker:
    """Track umbrellas across consecutive Pi frames.

    This tracker is intentionally simple. It uses bbox IoU to keep stable
    track IDs and an optional gallery to attach registered umbrella IDs.
    """

    def __init__(
        self,
        pipeline: UmbrellaPipeline,
        gallery: dict[str, list[float]] | None = None,
        iou_threshold: float = 0.30,
        match_threshold: float = 0.75,
        grace_frames: int = 2,
    ) -> None:
        self.pipeline = pipeline
        self.gallery: dict[str, list[float]] = gallery or {}
        self.iou_threshold = iou_threshold
        self.match_threshold = match_threshold
        self.grace_frames = grace_frames

        self._tracks: list[TrackedUmbrella] = []  # current tracked objects
        self._missing_counts: dict[int, int] = {} # track_id → frames missing
        self._next_id: int = 1
        self._frame_number: int = 0

    def _assign_track_id(self) -> int:
        tid = self._next_id
        self._next_id += 1
        return tid

    def update(self, image: str | Image.Image) -> FrameDiff:
        """Process one frame and return added, removed, and persisted tracks."""
        t0 = time.time()
        self._frame_number += 1

        # Run detection + identification
        scan = self.pipeline.scan_and_identify(
            image, self.gallery, threshold=self.match_threshold
        )

        # --- Match current detections to existing tracks via IoU ---
        prev_tracks = list(self._tracks)
        matched_prev: set[int] = set()    # indices into prev_tracks
        matched_curr: set[int] = set()    # indices into scan.umbrellas

        # Build IoU matrix and greedily match (highest IoU first)
        pairs: list[tuple[float, int, int]] = []
        for pi, pt in enumerate(prev_tracks):
            for ci, cu in enumerate(scan.umbrellas):
                iou = _iou(pt.detection.bbox, cu.detection.bbox)
                if iou >= self.iou_threshold:
                    pairs.append((iou, pi, ci))
        pairs.sort(key=lambda x: x[0], reverse=True)

        new_tracks: list[TrackedUmbrella] = []

        for _, pi, ci in pairs:
            if pi in matched_prev or ci in matched_curr:
                continue
            matched_prev.add(pi)
            matched_curr.add(ci)

            # Persist the track with updated detection/embedding
            cu = scan.umbrellas[ci]
            pt = prev_tracks[pi]
            pt.detection = cu.detection
            pt.embedding = cu.embedding
            pt.matched_user_id = cu.best_match_id
            pt.matched_score = cu.best_match_score
            pt.frames_seen += 1
            new_tracks.append(pt)
            # Clear any missing counter
            self._missing_counts.pop(pt.track_id, None)

        # --- Handle newly appeared umbrellas ---
        added: list[TrackedUmbrella] = []
        for ci, cu in enumerate(scan.umbrellas):
            if ci in matched_curr:
                continue
            track = TrackedUmbrella(
                track_id=self._assign_track_id(),
                detection=cu.detection,
                embedding=cu.embedding,
                matched_user_id=cu.best_match_id,
                matched_score=cu.best_match_score,
                frames_seen=1,
            )
            added.append(track)
            new_tracks.append(track)

        # --- Handle potentially removed umbrellas (with grace period) ---
        removed: list[TrackedUmbrella] = []
        for pi, pt in enumerate(prev_tracks):
            if pi in matched_prev:
                continue
            # Not seen in this frame — increment missing counter
            miss_count = self._missing_counts.get(pt.track_id, 0) + 1
            if miss_count >= self.grace_frames:
                # Confirmed removal
                removed.append(pt)
                self._missing_counts.pop(pt.track_id, None)
            else:
                # Still within grace period — keep tracking
                self._missing_counts[pt.track_id] = miss_count
                new_tracks.append(pt)

        persisted = [t for t in new_tracks if t not in added]

        self._tracks = new_tracks

        return FrameDiff(
            added=added,
            removed=removed,
            persisted=persisted,
            all_current=new_tracks,
            frame_number=self._frame_number,
            latency_ms=round((time.time() - t0) * 1000, 1),
        )

    def reset(self) -> None:
        """Clear all tracking state."""
        self._tracks.clear()
        self._missing_counts.clear()
        self._frame_number = 0
        self._next_id = 1
