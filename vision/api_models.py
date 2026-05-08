from __future__ import annotations

from pydantic import BaseModel, Field


class DetectionOut(BaseModel):
    found: bool
    bbox: list[float] | None = None
    confidence: float | None = None
    class_id: int | None = None


class MatchOut(BaseModel):
    id: str
    score: float


class RegisterRequest(BaseModel):
    image_path: str = Field(..., description="Local image path visible to the vision service.")


class RegisterResponse(BaseModel):
    success: bool
    embedding: list[float]
    hsv_histogram: list[float] | None = None
    detection: DetectionOut
    used_fallback: bool
    latency_ms: float
    model_version: str


class ScannedUmbrellaOut(BaseModel):
    crop_index: int
    bbox: list[float]
    confidence: float
    class_id: int
    embedding: list[float]
    hsv_histogram: list[float] | None = None


class ScanRequest(BaseModel):
    image_path: str = Field(..., description="Local Pi scene image path visible to the vision service.")


class ScanResponse(BaseModel):
    success: bool
    num_detected: int
    umbrellas: list[ScannedUmbrellaOut]
    latency_ms: float
    model_version: str


class IdentifyRequest(BaseModel):
    image_path: str = Field(..., description="Local Pi scene image path visible to the vision service.")
    gallery: dict[str, list[float]] = Field(
        default_factory=dict,
        description="Mapping from backend umbrella_id/session_id to stored CLIP embedding.",
    )
    gallery_features: dict[str, dict[str, list[float]]] | None = Field(
        default=None,
        description=(
            "Optional richer gallery carrying per-id {embedding, hsv_histogram}. "
            "When present, enables HSV-aware fused matching in the CLIP ambiguity band. "
            "When absent, falls back to plain CLIP cosine via `gallery`."
        ),
    )
    threshold: float | None = None


class IdentifiedUmbrellaOut(BaseModel):
    crop_index: int
    bbox: list[float]
    detection_confidence: float
    class_id: int
    embedding: list[float]
    hsv_histogram: list[float] | None = None
    best_match_id: str | None
    best_match_score: float
    secondary_score: float = 0.0
    best_variant_label: str | None = None
    is_match: bool
    all_matches: list[MatchOut]


class IdentifyResponse(BaseModel):
    success: bool
    num_detected: int
    threshold: float
    matches: list[IdentifiedUmbrellaOut]
    latency_ms: float
    model_version: str


class CompareRequest(BaseModel):
    image_path_a: str
    image_path_b: str


class CompareResponse(BaseModel):
    success: bool
    similarity: float
    model_version: str


class HealthResponse(BaseModel):
    ok: bool
    model_loaded: bool
    model_version: str
