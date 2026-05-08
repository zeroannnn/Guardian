from __future__ import annotations

from fastapi import FastAPI, HTTPException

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
    return health()


@app.post("/vision/register", response_model=RegisterResponse)
def post_register(request: RegisterRequest) -> RegisterResponse:
    try:
        return register_image(request.image_path)
    except Exception as exc:
        raise _as_http_error(exc) from exc


@app.post("/vision/scan", response_model=ScanResponse)
def post_scan(request: ScanRequest) -> ScanResponse:
    try:
        return scan_image(request.image_path)
    except Exception as exc:
        raise _as_http_error(exc) from exc


@app.post("/vision/identify", response_model=IdentifyResponse)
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


@app.post("/vision/compare", response_model=CompareResponse)
def post_compare(request: CompareRequest) -> CompareResponse:
    try:
        return compare_images(request.image_path_a, request.image_path_b)
    except Exception as exc:
        raise _as_http_error(exc) from exc