from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

from vision.api_models import (
    CompareResponse,
    DetectionOut,
    HealthResponse,
    IdentifiedUmbrellaOut,
    IdentifyResponse,
    MatchOut,
    RegisterResponse,
    ScanResponse,
    ScannedUmbrellaOut,
)
from vision.pipeline import Detection, RegisterResult, ScanResult, UmbrellaPipeline


def _validate_image_path(image_path: str) -> str:
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Image not found: {image_path}")
    if not path.is_file():
        raise ValueError(f"Image path is not a file: {image_path}")
    return str(path)


def _bbox_to_list(bbox: tuple[float, float, float, float]) -> list[float]:
    return [round(float(value), 2) for value in bbox]


def _detection_to_out(detection: Detection | None) -> DetectionOut:
    if detection is None:
        return DetectionOut(found=False)

    return DetectionOut(
        found=True,
        bbox=_bbox_to_list(detection.bbox),
        confidence=round(float(detection.confidence), 4),
        class_id=int(detection.class_id),
    )


def _register_to_response(result: RegisterResult) -> RegisterResponse:
    return RegisterResponse(
        success=True,
        embedding=[float(value) for value in result.embedding],
        hsv_histogram=[float(value) for value in result.hsv_histogram],
        detection=_detection_to_out(result.detection),
        used_fallback=bool(result.used_fallback),
        latency_ms=float(result.latency_ms),
        model_version=get_pipeline().model_version,
    )


def _scan_to_response(result: ScanResult) -> ScanResponse:
    umbrellas: list[ScannedUmbrellaOut] = []

    for index, umbrella in enumerate(result.umbrellas):
        det = umbrella.detection
        umbrellas.append(
            ScannedUmbrellaOut(
                crop_index=index,
                bbox=_bbox_to_list(det.bbox),
                confidence=round(float(det.confidence), 4),
                class_id=int(det.class_id),
                embedding=[float(value) for value in umbrella.embedding],
                hsv_histogram=[float(value) for value in umbrella.hsv_histogram],
            )
        )

    return ScanResponse(
        success=True,
        num_detected=int(result.num_detected),
        umbrellas=umbrellas,
        latency_ms=float(result.latency_ms),
        model_version=get_pipeline().model_version,
    )


def _identify_to_response(result: ScanResult, threshold: float) -> IdentifyResponse:
    matches: list[IdentifiedUmbrellaOut] = []

    for index, umbrella in enumerate(result.umbrellas):
        det = umbrella.detection
        best_score = float(umbrella.best_match_score)
        best_id = umbrella.best_match_id

        matches.append(
            IdentifiedUmbrellaOut(
                crop_index=index,
                bbox=_bbox_to_list(det.bbox),
                detection_confidence=round(float(det.confidence), 4),
                class_id=int(det.class_id),
                embedding=[float(value) for value in umbrella.embedding],
                hsv_histogram=[float(value) for value in umbrella.hsv_histogram],
                best_match_id=best_id,
                best_match_score=round(best_score, 4),
                secondary_score=round(float(umbrella.secondary_score), 4),
                best_variant_label=umbrella.best_variant_label,
                is_match=best_id is not None,
                all_matches=[
                    MatchOut(id=match_id, score=round(float(score), 4))
                    for match_id, score in umbrella.all_matches
                ],
            )
        )

    return IdentifyResponse(
        success=True,
        num_detected=int(result.num_detected),
        threshold=float(threshold),
        matches=matches,
        latency_ms=float(result.latency_ms),
        model_version=get_pipeline().model_version,
    )


@lru_cache(maxsize=1)
def get_pipeline() -> UmbrellaPipeline:
    return UmbrellaPipeline()


def health() -> HealthResponse:
    pipe = get_pipeline() if get_pipeline.cache_info().currsize > 0 else None
    return HealthResponse(
        ok=True,
        model_loaded=pipe is not None,
        model_version=pipe.model_version if pipe is not None else "not-loaded",
    )


def register_image(image_path: str) -> RegisterResponse:
    pipe = get_pipeline()
    result = pipe.register(_validate_image_path(image_path))
    return _register_to_response(result)


def scan_image(image_path: str) -> ScanResponse:
    pipe = get_pipeline()
    result = pipe.scan(_validate_image_path(image_path))
    return _scan_to_response(result)


def identify_image(
    image_path: str,
    gallery: dict[str, list[float]],
    threshold: float | None = None,
    gallery_features: dict[str, dict[str, list[float]]] | None = None,
) -> IdentifyResponse:
    pipe = get_pipeline()
    actual_threshold = pipe.match_threshold(threshold)
    result = pipe.scan_and_identify(
        _validate_image_path(image_path),
        gallery,
        threshold=actual_threshold,
        gallery_features=gallery_features,
    )
    return _identify_to_response(result, actual_threshold)


def compare_images(image_path_a: str, image_path_b: str) -> CompareResponse:
    pipe = get_pipeline()
    similarity = pipe.compare(
        _validate_image_path(image_path_a),
        _validate_image_path(image_path_b),
    )
    return CompareResponse(
        success=True,
        similarity=float(similarity),
        model_version=pipe.model_version,
    )


def register_image_dict(image_path: str) -> dict[str, Any]:
    return register_image(image_path).model_dump()


def scan_image_dict(image_path: str) -> dict[str, Any]:
    return scan_image(image_path).model_dump()


def identify_image_dict(
    image_path: str,
    gallery: dict[str, list[float]],
    threshold: float | None = None,
    gallery_features: dict[str, dict[str, list[float]]] | None = None,
) -> dict[str, Any]:
    return identify_image(image_path, gallery, threshold, gallery_features).model_dump()


def compare_images_dict(image_path_a: str, image_path_b: str) -> dict[str, Any]:
    return compare_images(image_path_a, image_path_b).model_dump()
