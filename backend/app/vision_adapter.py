from __future__ import annotations

import json
from pathlib import Path
from urllib import error, parse, request

from app.config import get_settings


def resolve_local_image_path(image_ref: str | None) -> str | None:
    if not image_ref:
        return None

    candidate = Path(image_ref)
    if candidate.exists():
        return str(candidate.resolve())

    parsed = parse.urlparse(image_ref)
    if parsed.scheme in {"http", "https", "s3"}:
        return None

    if image_ref.startswith("/uploads/"):
        relative_path = image_ref.removeprefix("/uploads/")
        local_path = get_settings().upload_dir / relative_path
        if local_path.exists():
            return str(local_path.resolve())

    return None


def _post_json(path: str, payload: dict) -> dict:
    settings = get_settings()
    url = f"{settings.vision_service_url}{path}"
    body = json.dumps(payload).encode("utf-8")
    req = request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")

    try:
        with request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="ignore")
        raise RuntimeError(f"Vision service returned HTTP {exc.code}: {detail or exc.reason}") from exc
    except error.URLError as exc:
        raise RuntimeError(f"Could not reach vision service at {url}: {exc.reason}") from exc


def register_phone_photo(image_path: str) -> dict:
    return _post_json("/vision/register", {"image_path": image_path})


def identify_scene(
    image_path: str,
    gallery: dict[str, list[float]],
    threshold: float | None = None,
) -> dict:
    payload: dict = {"image_path": image_path, "gallery": gallery}
    if threshold is not None:
        payload["threshold"] = threshold
    return _post_json("/vision/identify", payload)


def compare_images(image_path_a: str, image_path_b: str) -> dict:
    return _post_json("/vision/compare", {"image_path_a": image_path_a, "image_path_b": image_path_b})
