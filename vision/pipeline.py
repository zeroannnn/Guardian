from __future__ import annotations

import time
from pathlib import Path
from typing import Any

from PIL import Image

from vision.clip.encoder import ClipEncoder
from vision.config import get_config, resolve_path
from vision.detector import YoloDetector
from vision.dino.encoder import DinoEncoder
from vision.masking.masker import ForegroundMasker
from vision.matching import (
    cosine_sim,
    encode_with_tta,
    fused_match,
    hist_cosine,
    hsv_histogram,
    matching_threshold,
    variant_embeddings,
)
from vision.pipeline_models import Detection, RegisterResult, ScanResult, ScannedUmbrella
from vision.tracking import SceneTracker


class UmbrellaPipeline:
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
        self.device = device
        self.detector = YoloDetector(
            weights=yolo_weights,
            conf=yolo_conf,
            imgsz=yolo_imgsz,
            crop_padding=crop_padding,
        )
        self.yolo_weights_path = self.detector.weights_path
        self.yolo_conf = self.detector.conf
        self.yolo_imgsz = self.detector.imgsz
        self.crop_padding = crop_padding

        self.embedding_backend, self.embedder, embedder_version = self._build_embedder(
            device=device,
            embedding_backend=embedding_backend,
            clip_model=clip_model,
            clip_pretrained=clip_pretrained,
        )
        self.clip = self.embedder if self.embedding_backend == "clip" else None

        self.mask_backend, self.masker = self._build_masker(mask_backend=mask_backend, device=device)
        self.model_version = self._build_model_version(embedder_version)

    def _build_embedder(
        self,
        device: str,
        embedding_backend: str | None,
        clip_model: str | None,
        clip_pretrained: str | None,
    ) -> tuple[str, Any, str]:
        backend = (embedding_backend or get_config("embedding", "backend", default="clip")).lower()
        if backend == "clip":
            weights_path = resolve_path(get_config("clip", "inference", "weights"))
            model_name = clip_model or get_config("clip", "inference", "model", default="ViT-B-32")
            pretrained = clip_pretrained or get_config("clip", "inference", "pretrained", default="openai")
            embedder = ClipEncoder(
                model_name=model_name,
                pretrained=pretrained,
                weights_path=str(weights_path) if weights_path else None,
                device=device,
            )
            return backend, embedder, f"clip-{model_name.lower()}"
        if backend == "dino":
            model_name = get_config("dino", "inference", "model", default="facebook/dinov2-base")
            weights_path = resolve_path(get_config("dino", "inference", "weights"))
            embedder = DinoEncoder(
                model_name=model_name,
                weights_path=str(weights_path) if weights_path else None,
                device=device,
                local_files_only=bool(get_config("dino", "inference", "local_files_only", default=False)),
            )
            return backend, embedder, model_name.replace("facebook/", "").replace("/", "-")
        raise ValueError(f"Unsupported embedding backend: {backend}")

    def _build_masker(self, mask_backend: str | None, device: str) -> tuple[str, ForegroundMasker]:
        backend = (mask_backend or get_config("masking", "backend", default="none")).lower()
        checkpoint = resolve_path(get_config("masking", "sam_checkpoint"))
        masker = ForegroundMasker(
            backend=backend,
            sam_checkpoint=str(checkpoint) if checkpoint else None,
            sam_model_type=get_config("masking", "sam_model_type", default="vit_b"),
            sam_device=get_config("masking", "sam_device", default=device),
            background=get_config("masking", "background", default="white"),
        )
        return backend, masker

    def _build_model_version(self, embedder_version: str) -> str:
        detector_name = Path(self.yolo_weights_path).stem
        version = f"{detector_name}+{embedder_version}"
        if self.mask_backend != "none":
            version += f"+{self.mask_backend}-mask"
        return version

    def _load_image(self, image: str | Image.Image) -> Image.Image:
        return self.detector.load_image(image)

    def _crop_with_padding(self, image: Image.Image, bbox: tuple[float, float, float, float]) -> Image.Image:
        return self.detector.crop_with_padding(image, bbox)

    def _prepare_crop(self, image: Image.Image, bbox: tuple[float, float, float, float]) -> Image.Image:
        if self.mask_backend == "none":
            return self._crop_with_padding(image, bbox)
        return self.masker.mask_crop(image, bbox, padding=self.crop_padding)

    def _detect_all(self, image: Image.Image, **kwargs: Any) -> list[Detection]:
        return self.detector.detect_all(image, **kwargs)

    def _detect_with_retry(self, image: Image.Image) -> list[Detection]:
        return self.detector.detect_for_register(image)

    def _detect_for_scan(self, image: Image.Image) -> list[Detection]:
        return self.detector.detect_for_scan(image)

    def _encode_crop(self, crop: Image.Image) -> list[float]:
        return encode_with_tta(self.embedder, crop)

    def match_threshold(self, override: float | None = None) -> float:
        return matching_threshold(self.embedding_backend, override)

    def register(self, image: str | Image.Image, strict: bool = True) -> RegisterResult:
        t0 = time.time()
        pil = self._load_image(image)
        detections = self._detect_with_retry(pil)

        if not detections:
            if strict:
                raise ValueError(
                    "No umbrella detected in image. Try better lighting, "
                    "a plainer background, or move the umbrella closer to the camera."
                )
            crop = pil
            detection = None
            used_fallback = True
        else:
            detection = detections[0]
            crop = self._prepare_crop(pil, detection.bbox)
            used_fallback = False

        return RegisterResult(
            detection=detection,
            crop=crop,
            embedding=self._encode_crop(crop),
            hsv_histogram=hsv_histogram(crop),
            used_fallback=used_fallback,
            latency_ms=round((time.time() - t0) * 1000, 1),
        )

    def scan(self, image: str | Image.Image) -> ScanResult:
        t0 = time.time()
        pil = self._load_image(image)
        umbrellas: list[ScannedUmbrella] = []
        for detection in self._detect_for_scan(pil):
            crop = self._prepare_crop(pil, detection.bbox)
            umbrellas.append(ScannedUmbrella(
                detection=detection,
                crop=crop,
                embedding=self._encode_crop(crop),
                hsv_histogram=hsv_histogram(crop),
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
        threshold: float | None = None,
        gallery_features: dict[str, dict[str, list[float]]] | None = None,
    ) -> ScanResult:
        result = self.scan(image)
        actual_threshold = self.match_threshold(threshold)
        for umbrella in result.umbrellas:
            search_records = variant_embeddings(self.embedder, umbrella.crop)
            matches: list[tuple[str, float]] = []
            best_id: str | None = None
            best_score = 0.0
            best_secondary = 0.0
            best_variant_label: str | None = None
            top_variant_label: str | None = None
            top_variant_score = -1.0

            for umbrella_id, embedding in gallery.items():
                if not search_records:
                    continue
                best_gallery_score = -1.0
                best_gallery_hist = 0.0
                best_gallery_variant = "identity"
                best_gallery_match = False
                gallery_hist = None
                if gallery_features and umbrella_id in gallery_features:
                    gallery_hist = gallery_features[umbrella_id].get("hsv_histogram")

                for label, variant_embedding, variant_hist in search_records:
                    if len(variant_embedding) != len(embedding):
                        continue
                    embedding_score = cosine_sim(variant_embedding, embedding)
                    hist_score = hist_cosine(variant_hist, gallery_hist)
                    score, is_match, _ = fused_match(
                        self.embedding_backend,
                        embedding_score,
                        hist_score,
                        actual_threshold,
                    )
                    if score > best_gallery_score:
                        best_gallery_score = score
                        best_gallery_hist = hist_score
                        best_gallery_variant = label
                        best_gallery_match = is_match

                if best_gallery_score < 0.0:
                    continue
                matches.append((umbrella_id, best_gallery_score))
                if best_gallery_score > top_variant_score:
                    top_variant_score = best_gallery_score
                    top_variant_label = best_gallery_variant
                if best_gallery_match and best_gallery_score > best_score:
                    best_id = umbrella_id
                    best_score = best_gallery_score
                    best_secondary = best_gallery_hist
                    best_variant_label = best_gallery_variant

            matches.sort(key=lambda item: item[1], reverse=True)
            umbrella.all_matches = matches
            umbrella.best_match_id = best_id
            umbrella.best_match_score = best_score
            umbrella.secondary_score = best_secondary
            umbrella.best_variant_label = best_variant_label or top_variant_label
        return result

    def compare(self, image_a: str | Image.Image, image_b: str | Image.Image) -> float:
        anchor = self.register(image_a, strict=False)
        candidate = self.register(image_b, strict=False)
        best_score = cosine_sim(anchor.embedding, candidate.embedding)
        for _, variant_embedding, _ in variant_embeddings(self.embedder, candidate.crop):
            if len(anchor.embedding) != len(variant_embedding):
                continue
            best_score = max(best_score, cosine_sim(anchor.embedding, variant_embedding))
        return best_score


__all__ = [
    "Detection",
    "RegisterResult",
    "ScanResult",
    "ScannedUmbrella",
    "SceneTracker",
    "UmbrellaPipeline",
]
