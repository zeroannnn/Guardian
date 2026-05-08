from __future__ import annotations

from pathlib import Path
import uuid

from PIL import Image, ImageDraw, ImageOps

from app.config import get_settings


def save_annotated_preview(
    image_path: str,
    boxes: list[list[float]],
    *,
    prefix: str,
    labels: list[str] | None = None,
) -> str | None:
    path = Path(image_path)
    if not path.exists():
        return None

    image = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    draw = ImageDraw.Draw(image)

    for index, box in enumerate(boxes):
        if len(box) != 4:
            continue
        x1, y1, x2, y2 = [float(value) for value in box]
        color = "#ff4d4f" if index == 0 else "#00b894"
        draw.rectangle((x1, y1, x2, y2), outline=color, width=8)
        if labels and index < len(labels) and labels[index]:
            draw.text((x1 + 10, max(0.0, y1 - 28.0)), labels[index], fill=color)

    settings = get_settings()
    target_dir = settings.upload_dir / "annotated"
    target_dir.mkdir(parents=True, exist_ok=True)
    filename = f"{prefix}_{uuid.uuid4().hex}.jpg"
    target = target_dir / filename
    image.save(target, format="JPEG", quality=90)
    return f"/uploads/annotated/{filename}"
