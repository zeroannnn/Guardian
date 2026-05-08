from __future__ import annotations

import os

from fastapi import Depends, FastAPI, Header, HTTPException

from vision.adapter import compare_images, health, identify_image, register_image, scan_image
from vision.api_models import (
    CompareRequest,
    CompareResponse,
    HealthResponse,
    IdentifyRequest,
    IdentifyResponse,
    RegisterRequest,
    RegisterResponse,
    ScanRequest,
    ScanResponse,
)


app = FastAPI(title="GuardianRack Vision Service")


def require_api_key(x_api_key: str | None = Header(default=None)) -> None:
    """Lightweight shared-secret check between the backend Lambda and this service.

    Env-gated: when ``VISION_API_KEY`` is unset (typical for local dev) the
    check is skipped entirely. When set, every endpoint except /health rejects
    requests that don't present a matching ``X-API-Key`` header — this is the
    cheap auth model used in the AWS-only deployment where the EC2 instance is
    publicly reachable on :8001.
    """
    expected = os.environ.get("VISION_API_KEY", "").strip()
    if not expected:
        return
    if not x_api_key or x_api_key.strip() != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing X-API-Key.")


def _as_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        # 422 for "no umbrella detected" — distinguishes the user-fixable
        # condition from a 400 schema error so the backend can translate it
        # to a friendly retake-photo message.
        return HTTPException(status_code=422, detail=str(exc))
    return HTTPException(status_code=500, detail=f"Vision inference failed: {exc}")


@app.get("/health", response_model=HealthResponse)
def get_health() -> HealthResponse:
    """Health endpoint stays public so EC2/load-balancer probes don't need the API key."""
    return health()


@app.post("/vision/register", response_model=RegisterResponse, dependencies=[Depends(require_api_key)])
def post_register(request: RegisterRequest) -> RegisterResponse:
    try:
        return register_image(request.image_path)
    except Exception as exc:
        raise _as_http_error(exc) from exc


@app.post("/vision/scan", response_model=ScanResponse, dependencies=[Depends(require_api_key)])
def post_scan(request: ScanRequest) -> ScanResponse:
    try:
        return scan_image(request.image_path)
    except Exception as exc:
        raise _as_http_error(exc) from exc


@app.post("/vision/identify", response_model=IdentifyResponse, dependencies=[Depends(require_api_key)])
def post_identify(request: IdentifyRequest) -> IdentifyResponse:
    try:
        return identify_image(
            request.image_path,
            request.gallery,
            threshold=request.threshold,
            gallery_features=request.gallery_features,
        )
    except Exception as exc:
        raise _as_http_error(exc) from exc


@app.post("/vision/compare", response_model=CompareResponse, dependencies=[Depends(require_api_key)])
def post_compare(request: CompareRequest) -> CompareResponse:
    try:
        return compare_images(request.image_path_a, request.image_path_b)
    except Exception as exc:
        raise _as_http_error(exc) from exc