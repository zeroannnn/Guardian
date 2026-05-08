from __future__ import annotations

from dataclasses import dataclass, field

from PIL import Image


@dataclass
class Detection:
    bbox: tuple[float, float, float, float]
    confidence: float
    class_id: int


@dataclass
class RegisterResult:
    detection: Detection | None
    crop: Image.Image
    embedding: list[float]
    hsv_histogram: list[float]
    used_fallback: bool = False
    latency_ms: float = 0.0


@dataclass
class ScannedUmbrella:
    detection: Detection
    crop: Image.Image
    embedding: list[float]
    hsv_histogram: list[float]
    best_match_id: str | None = None
    best_match_score: float = 0.0
    secondary_score: float = 0.0
    best_variant_label: str | None = None
    all_matches: list[tuple[str, float]] = field(default_factory=list)


@dataclass
class ScanResult:
    umbrellas: list[ScannedUmbrella]
    num_detected: int = 0
    latency_ms: float = 0.0


@dataclass
class TrackedUmbrella:
    track_id: int
    detection: Detection
    embedding: list[float]
    matched_user_id: str | None = None
    matched_score: float = 0.0
    frames_seen: int = 1


@dataclass
class FrameDiff:
    added: list[TrackedUmbrella]
    removed: list[TrackedUmbrella]
    persisted: list[TrackedUmbrella]
    all_current: list[TrackedUmbrella]
    frame_number: int = 0
    latency_ms: float = 0.0
