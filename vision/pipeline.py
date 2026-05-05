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

import numpy as np
import torch
import torch.nn.functional as F
import yaml
from PIL import Image
from ultralytics import YOLO

from vision.clip.encoder import ClipEncoder
from vision.dino.encoder import DinoEncoder
from vision.sam.masker import ForegroundMasker

# Plan A constants — see docs/research-umbrella-cv-best-practices.md §5.
# Ambiguity band of CLIP cosine where the HSV histogram secondary cue acts as
# a tie-breaker. Below `lo`: confident no-match. Above `hi`: confident match.
# Inside the band: fused score must clear the threshold to count as a match.
TTA_VARIANTS_PER_IMAGE = 4         # orig + h-flip + 2 centre crops
HSV_BINS = (16, 16, 4)             # 1024-d HSV histogram
AMBIGUITY_LO = 0.45                # below this cosine: never match
AMBIGUITY_HI = 0.70                # above this cosine: match without secondary cue
FUSE_WEIGHT_CLIP = 0.7             # in the ambiguity band: 0.7*clip + 0.3*hist
FUSE_WEIGHT_HIST = 0.3
RETRY_CONF_FACTOR = 0.5            # YOLO retry confidence on the first miss
HIRES_IMGSZ = 1280                 # detection-escalation imgsz when default 640 misses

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
    embedding: list[float]                     # CLIP 512-d embedding (TTA-averaged)
    hsv_histogram: list[float]                 # 1024-d HSV color histogram
    used_fallback: bool = False                # True if YOLO missed
    latency_ms: float = 0.0                    # total processing time


@dataclass
class ScannedUmbrella:
    """One detected umbrella in a Pi scene, with match results."""
    detection: Detection
    crop: Image.Image
    embedding: list[float]
    hsv_histogram: list[float]
    # Match results (populated by scan_and_identify)
    best_match_id: str | None = None
    best_match_score: float = 0.0
    secondary_score: float = 0.0               # HSV cosine of the top match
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
    """Run YOLO detection, optional masking, and image embedding."""

    def __init__(
        self,
        yolo_weights: str | None = None,
        clip_model: str | None = None,
        clip_pretrained: str | None = None,
        device: str = "cpu",
        yolo_conf: float | None = None,
        yolo_imgsz: int | None = None,
        crop_padding: float = 0.10,
        embedding_backend: str | None = None,
        mask_backend: str | None = None,
    ) -> None:
        config = yaml.safe_load(CONFIG.read_text(encoding="utf-8"))

        # --- YOLO ---
        yolo_cfg = config["yolo"]["inference"]
        if yolo_weights is None:
            weights_path = Path(yolo_cfg["model"])
            if not weights_path.is_absolute():
                weights_path = ROOT / weights_path
        else:
            weights_path = Path(yolo_weights)
        if not weights_path.exists():
            raise FileNotFoundError(f"YOLO weights not found: {weights_path}")
        self.yolo = YOLO(str(weights_path))
        self.yolo_weights_path = str(weights_path)
        self.yolo_conf = float(yolo_conf if yolo_conf is not None else yolo_cfg.get("conf", 0.20))
        self.yolo_imgsz = int(yolo_imgsz if yolo_imgsz is not None else yolo_cfg.get("imgsz", 640))

        # --- Embedding backend ---
        embedding_cfg = config.get("embedding", {})
        self.embedding_backend = (embedding_backend or embedding_cfg.get("backend", "clip")).lower()

        if self.embedding_backend == "clip":
            clip_cfg = config.get("clip", {}).get("inference", {})
            clip_weights = clip_cfg.get("weights")
            clip_weights_path = str(ROOT / clip_weights) if clip_weights else None
            self.embedder = ClipEncoder(
                model_name=clip_model or clip_cfg.get("model", "ViT-B-32"),
                pretrained=clip_pretrained or clip_cfg.get("pretrained", "openai"),
                weights_path=clip_weights_path,
                device=device,
            )
            self.embedding_dim = 512
            embedder_version = f"clip-{clip_cfg.get('model', 'ViT-B-32').lower()}"
        elif self.embedding_backend == "dino":
            dino_cfg = config.get("dino", {}).get("inference", {})
            dino_weights = dino_cfg.get("weights")
            dino_weights_path = str(ROOT / dino_weights) if dino_weights else None
            dino_model = dino_cfg.get("model", "facebook/dinov2-base")
            self.embedder = DinoEncoder(
                model_name=dino_model,
                weights_path=dino_weights_path,
                device=device,
                local_files_only=bool(dino_cfg.get("local_files_only", False)),
            )
            self.embedding_dim = 768
            embedder_version = dino_model.replace("facebook/", "").replace("/", "-")
        else:
            raise ValueError(f"Unsupported embedding backend: {self.embedding_backend}")

        # Backward-compatible alias for older scripts that directly accessed pipe.clip.
        self.clip = self.embedder if self.embedding_backend == "clip" else None

        # --- Optional foreground masking ---
        masking_cfg = config.get("masking", {})
        self.mask_backend = (mask_backend or masking_cfg.get("backend", "none")).lower()
        sam_checkpoint = masking_cfg.get("sam_checkpoint")
        if sam_checkpoint and not Path(sam_checkpoint).is_absolute():
            sam_checkpoint = str(ROOT / sam_checkpoint)
        self.masker = ForegroundMasker(
            backend=self.mask_backend,
            sam_checkpoint=sam_checkpoint,
            sam_model_type=masking_cfg.get("sam_model_type", "vit_b"),
            sam_device=masking_cfg.get("sam_device", device),
            background=masking_cfg.get("background", "white"),
        )

        self.model_version = f"yolo11s+{embedder_version}"
        if self.mask_backend != "none":
            self.model_version += f"+{self.mask_backend}-mask"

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

    def _prepare_crop(
        self,
        image: Image.Image,
        bbox: tuple[float, float, float, float],
    ) -> Image.Image:
        """Crop with padding, then optionally apply foreground masking."""
        if self.mask_backend == "none":
            return self._crop_with_padding(image, bbox)

        # SAM/GrabCut need original-image coordinates.
        return self.masker.mask_crop(image, bbox, padding=self.crop_padding)

    def _detect_all(
        self,
        image: Image.Image,
        conf: float | None = None,
        imgsz: int | None = None,
        augment: bool = False,
    ) -> list[Detection]:
        """Run YOLO and return all detections sorted by confidence."""
        kwargs: dict[str, Any] = {
            "source": image,
            "conf": conf if conf is not None else self.yolo_conf,
            "imgsz": imgsz if imgsz is not None else self.yolo_imgsz,
            "verbose": False,
        }
        if augment:
            kwargs["augment"] = True
        results = self.yolo.predict(**kwargs)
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

    def _detect_with_retry(self, image: Image.Image) -> list[Detection]:
        """Detect for registration photos; on miss, escalate to high-res + TTA augment.

        Order of attempts:
          1. default conf + default imgsz=640 (fast path, hits ~95% of well-
             framed Pi rack scenes)
          2. default conf + imgsz=HIRES_IMGSZ + augment=True (high-resolution
             phone photos: 1215x1620 portrait gets letterboxed to ~640x853 at
             default size, shrinking a folded umbrella below the kaggle-fine-
             tuned model's recall threshold; empirically lifts conf from 0
             to ~0.68 on indoor-black-umbrella photos)
          3. half conf + HIRES_IMGSZ + augment=True (last-resort low-contrast
             salvage before strict mode raises)

        This helper is only for register(), not scan(). It helps close-up phone
        photos but is too aggressive for cluttered Pi scene images.
        """
        detections = self._detect_all(image)
        if detections:
            return detections
        # Escalation 1: bump resolution + TTA, keep default confidence.
        detections = self._detect_all(image, imgsz=HIRES_IMGSZ, augment=True)
        if detections:
            return detections
        # Escalation 2: half confidence at high resolution + TTA. Last chance.
        retry_conf = max(0.05, self.yolo_conf * RETRY_CONF_FACTOR)
        return self._detect_all(
            image, conf=retry_conf, imgsz=HIRES_IMGSZ, augment=True,
        )

    def _encode_with_tta(self, crop: Image.Image) -> list[float]:
        """Plan A item 2: average CLIP embedding across light TTA variants.

        Variants: [orig, horizontal-flip, 90% centre crop, 80% centre crop].
        Final vector is L2-renormalised — averaging unit vectors does not
        preserve norm, so we restore it before returning.
        """
        w, h = crop.size
        variants = [
            crop,
            crop.transpose(Image.FLIP_LEFT_RIGHT),
            crop.crop((int(w * 0.05), int(h * 0.05), int(w * 0.95), int(h * 0.95))),
            crop.crop((int(w * 0.10), int(h * 0.10), int(w * 0.90), int(h * 0.90))),
        ]
        embeddings = self.embedder.encode_batch(variants)
        avg = np.asarray(embeddings, dtype=np.float32).mean(axis=0)
        norm = float(np.linalg.norm(avg))
        if norm > 0:
            avg = avg / norm
        return avg.astype(np.float32).tolist()

    @staticmethod
    def _hsv_histogram(image: Image.Image) -> list[float]:
        """Plan A item 3: L1-normalised HSV color histogram of an image.

        16 hue bins x 16 saturation bins x 4 value bins = 1024-d. PIL's HSV
        mode encodes each channel as 0..255. The histogram is L1-normalised so
        cosine on it behaves like Bhattacharyya similarity — values in [0, 1].
        """
        hsv = np.asarray(image.convert("HSV"), dtype=np.uint8)
        h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
        hb, sb, vb = HSV_BINS
        h_idx = np.minimum((h.astype(np.int32) * hb) // 256, hb - 1)
        s_idx = np.minimum((s.astype(np.int32) * sb) // 256, sb - 1)
        v_idx = np.minimum((v.astype(np.int32) * vb) // 256, vb - 1)
        flat = (h_idx * sb * vb) + (s_idx * vb) + v_idx
        hist = np.bincount(flat.ravel(), minlength=hb * sb * vb).astype(np.float32)
        total = hist.sum()
        if total > 0:
            hist /= total
        return hist.tolist()

    @staticmethod
    def _cosine_sim(emb_a: list[float], emb_b: list[float]) -> float:
        a = torch.tensor(emb_a)
        b = torch.tensor(emb_b)
        return round(float(F.cosine_similarity(a, b, dim=0)), 4)

    @staticmethod
    def _hist_cosine(a: list[float] | None, b: list[float] | None) -> float:
        """Cosine of two HSV histograms; returns 0.0 if either is missing/empty."""
        if not a or not b:
            return 0.0
        av = np.asarray(a, dtype=np.float32)
        bv = np.asarray(b, dtype=np.float32)
        na = float(np.linalg.norm(av))
        nb = float(np.linalg.norm(bv))
        if na == 0.0 or nb == 0.0:
            return 0.0
        return round(float(np.dot(av, bv) / (na * nb)), 4)

    @staticmethod
    def _fused_match(clip_cos: float, hist_cos: float, threshold: float) -> tuple[float, bool]:
        """Plan A item 3: HSV-aware match decision.

        Returns (score_for_ranking, is_match). Outside the ambiguity band the
        CLIP cosine alone decides; inside, weighted fusion with HSV breaks ties.
        """
        if clip_cos < AMBIGUITY_LO:
            return clip_cos, False
        if clip_cos >= AMBIGUITY_HI:
            return clip_cos, clip_cos >= threshold
        fused = round(FUSE_WEIGHT_CLIP * clip_cos + FUSE_WEIGHT_HIST * hist_cos, 4)
        return fused, fused >= threshold

    def register(self, image: str | Image.Image, strict: bool = True) -> RegisterResult:
        """Return one embedding + HSV histogram for a user's registration photo.

        Plan A item 4: strict mode (default) refuses the whole-image fallback.
        On YOLO miss at default conf, we retry once at half conf; if that still
        misses, ``strict=True`` raises ``ValueError`` so the API layer can
        surface a clear "no umbrella detected" error to the user instead of
        silently encoding the dreamcatcher in the background.

        ``strict=False`` preserves the old fallback behaviour for callers that
        explicitly want it (e.g. the compare endpoint operating on arbitrary
        images, where giving up isn't acceptable).
        """
        t0 = time.time()
        pil = self._load_image(image)
        detections = self._detect_with_retry(pil)

        if detections:
            best = detections[0]
            crop = self._prepare_crop(pil, best.bbox)
            embedding = self._encode_with_tta(crop)
            hsv = self._hsv_histogram(crop)
            result = RegisterResult(
                detection=best, crop=crop, embedding=embedding,
                hsv_histogram=hsv, used_fallback=False,
            )
        else:
            if strict:
                raise ValueError(
                    "No umbrella detected in image. Try better lighting, "
                    "a plainer background, or move the umbrella closer to the camera."
                )
            embedding = self._encode_with_tta(pil)
            hsv = self._hsv_histogram(pil)
            result = RegisterResult(
                detection=None, crop=pil, embedding=embedding,
                hsv_histogram=hsv, used_fallback=True,
            )

        result.latency_ms = round((time.time() - t0) * 1000, 1)
        return result

    def scan(self, image: str | Image.Image) -> ScanResult:
        """Detect and embed all umbrellas in a Pi scene image."""
        t0 = time.time()
        pil = self._load_image(image)
        # Keep scan() aligned with the single-pass YOLO inference script.
        detections = self._detect_all(pil)

        umbrellas: list[ScannedUmbrella] = []
        for det in detections:
            crop = self._prepare_crop(pil, det.bbox)
            embedding = self._encode_with_tta(crop)
            hsv = self._hsv_histogram(crop)
            umbrellas.append(ScannedUmbrella(
                detection=det, crop=crop, embedding=embedding, hsv_histogram=hsv,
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
        threshold: float = 0.55,
        gallery_features: dict[str, dict[str, list[float]]] | None = None,
    ) -> ScanResult:
        """Scan a Pi scene and rank each crop against registered embeddings.

        ``gallery_features`` (Plan A item 3) is optional. When provided it maps
        ``id -> {"embedding": [...], "hsv_histogram": [...]}`` and triggers the
        HSV-aware fused match decision in the [AMBIGUITY_LO, AMBIGUITY_HI]
        cosine band. When absent, we fall back to plain CLIP cosine.
        """
        result = self.scan(image)

        for umbrella in result.umbrellas:
            matches: list[tuple[str, float]] = []
            best_id: str | None = None
            best_score: float = 0.0
            best_secondary: float = 0.0

            for uid, ref_emb in gallery.items():
                clip_cos = self._cosine_sim(umbrella.embedding, ref_emb)
                hist_cos = 0.0
                if gallery_features and uid in gallery_features:
                    ref_hist = gallery_features[uid].get("hsv_histogram")
                    hist_cos = self._hist_cosine(umbrella.hsv_histogram, ref_hist)
                fused, is_match = self._fused_match(clip_cos, hist_cos, threshold)
                matches.append((uid, fused))
                if is_match and fused > best_score:
                    best_id = uid
                    best_score = fused
                    best_secondary = hist_cos

            matches.sort(key=lambda x: x[1], reverse=True)
            umbrella.all_matches = matches
            umbrella.best_match_id = best_id
            umbrella.best_match_score = best_score
            umbrella.secondary_score = best_secondary

        return result

    def compare(
        self,
        image_a: str | Image.Image,
        image_b: str | Image.Image,
    ) -> float:
        """Compare two single-umbrella images after YOLO-crop + embedding.

        Uses ``strict=False`` so callers that pass arbitrary images (test
        scripts, demos) still get a similarity score even when YOLO misses.
        """
        reg_a = self.register(image_a, strict=False)
        reg_b = self.register(image_b, strict=False)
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
        match_threshold: float = 0.55,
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
