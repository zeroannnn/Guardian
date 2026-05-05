from __future__ import annotations

from pathlib import Path

import numpy as np
from PIL import Image


class ForegroundMasker:
    def __init__(
        self,
        backend: str = "none",
        sam_checkpoint: str | None = None,
        sam_model_type: str = "vit_b",
        sam_device: str = "cpu",
        background: str = "white",
    ) -> None:
        self.backend = backend.lower()
        self.sam_checkpoint = sam_checkpoint
        self.sam_model_type = sam_model_type
        self.sam_device = sam_device
        self.background = background
        self._sam_predictor = None
        if self.backend not in {"none", "grabcut", "sam"}:
            raise ValueError(f"Unsupported mask backend: {backend}")

    def mask_crop(
        self,
        image: Image.Image,
        bbox: tuple[float, float, float, float],
        padding: float = 0.0,
    ) -> Image.Image:
        crop_bbox = self._padded_bbox(image, bbox, padding)
        if self.backend == "none":
            return self._crop(image, crop_bbox)
        if self.backend == "grabcut":
            return self._grabcut_mask_crop(image, bbox, crop_bbox)
        return self._sam_mask_crop(image, bbox, crop_bbox)

    @staticmethod
    def _clip_bbox(
        image: Image.Image,
        bbox: tuple[float, float, float, float],
    ) -> tuple[int, int, int, int]:
        x1, y1, x2, y2 = [int(round(value)) for value in bbox]
        width, height = image.size
        return max(0, x1), max(0, y1), min(width, x2), min(height, y2)

    @classmethod
    def _padded_bbox(
        cls,
        image: Image.Image,
        bbox: tuple[float, float, float, float],
        padding: float,
    ) -> tuple[int, int, int, int]:
        x1, y1, x2, y2 = bbox
        pad_x = max(1.0, x2 - x1) * padding
        pad_y = max(1.0, y2 - y1) * padding
        return cls._clip_bbox(image, (x1 - pad_x, y1 - pad_y, x2 + pad_x, y2 + pad_y))

    @classmethod
    def _crop(cls, image: Image.Image, bbox: tuple[float, float, float, float]) -> Image.Image:
        return image.crop(cls._clip_bbox(image, bbox)).convert("RGB")

    def _background_canvas(self, shape: tuple[int, int, int]) -> np.ndarray:
        if self.background == "black":
            return np.zeros(shape, dtype=np.uint8)
        if self.background == "mean":
            return np.full(shape, 127, dtype=np.uint8)
        return np.full(shape, 255, dtype=np.uint8)

    def _grabcut_mask_crop(
        self,
        image: Image.Image,
        bbox: tuple[float, float, float, float],
        crop_bbox: tuple[int, int, int, int],
    ) -> Image.Image:
        try:
            import cv2
        except ImportError as exc:
            raise ImportError("GrabCut masking requires opencv-python") from exc

        crop = self._crop(image, crop_bbox)
        original = np.asarray(crop.convert("RGB"), dtype=np.uint8)
        resized, scale = self._resize_for_masking(original)
        height, width = resized.shape[:2]
        if width < 8 or height < 8:
            return crop

        bx1, by1, bx2, by2 = self._clip_bbox(image, bbox)
        cx1, cy1, _, _ = crop_bbox
        rect = (
            max(1, int(round((bx1 - cx1) * scale))),
            max(1, int(round((by1 - cy1) * scale))),
            max(1, int(round((bx2 - bx1) * scale))),
            max(1, int(round((by2 - by1) * scale))),
        )
        mask = np.zeros((height, width), dtype=np.uint8)
        bgd = np.zeros((1, 65), dtype=np.float64)
        fgd = np.zeros((1, 65), dtype=np.float64)

        try:
            cv2.grabCut(resized, mask, rect, bgd, fgd, 3, cv2.GC_INIT_WITH_RECT)
        except cv2.error:
            return crop

        foreground = np.where((mask == cv2.GC_FGD) | (mask == cv2.GC_PR_FGD), 1, 0).astype(np.uint8)
        if scale != 1.0:
            foreground = cv2.resize(foreground, (original.shape[1], original.shape[0]), interpolation=cv2.INTER_NEAREST)
        canvas = self._background_canvas(original.shape)
        masked = original * foreground[:, :, None] + canvas * (1 - foreground[:, :, None])
        return Image.fromarray(masked.astype(np.uint8), mode="RGB")

    @staticmethod
    def _resize_for_masking(arr: np.ndarray, max_side: int = 900) -> tuple[np.ndarray, float]:
        height, width = arr.shape[:2]
        largest = max(height, width)
        if largest <= max_side:
            return arr, 1.0
        try:
            import cv2
        except ImportError:
            return arr, 1.0
        scale = max_side / float(largest)
        resized = cv2.resize(
            arr,
            (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
            interpolation=cv2.INTER_AREA,
        )
        return resized, scale

    def _load_sam_predictor(self):
        if self._sam_predictor is not None:
            return self._sam_predictor
        checkpoint = Path(self.sam_checkpoint or "")
        if not checkpoint.exists():
            raise FileNotFoundError(f"SAM checkpoint not found: {checkpoint}")
        try:
            from segment_anything import SamPredictor, sam_model_registry
        except ImportError as exc:
            raise ImportError("SAM backend requires segment-anything") from exc
        sam = sam_model_registry[self.sam_model_type](checkpoint=str(checkpoint))
        sam.to(device=self.sam_device)
        self._sam_predictor = SamPredictor(sam)
        return self._sam_predictor

    def _sam_mask_crop(
        self,
        image: Image.Image,
        bbox: tuple[float, float, float, float],
        crop_bbox: tuple[int, int, int, int],
    ) -> Image.Image:
        predictor = self._load_sam_predictor()
        arr = np.asarray(image.convert("RGB"), dtype=np.uint8)
        predictor.set_image(arr)
        x1, y1, x2, y2 = self._clip_bbox(image, bbox)
        box = np.asarray((x1, y1, x2, y2), dtype=np.float32)
        masks, scores, _ = predictor.predict(box=box, multimask_output=True)
        if len(masks) == 0:
            return self._crop(image, crop_bbox)

        mask = masks[self._select_sam_mask(masks, scores, box)].astype(np.uint8)
        cx1, cy1, cx2, cy2 = crop_bbox
        crop_arr = arr[cy1:cy2, cx1:cx2]
        crop_mask = mask[cy1:cy2, cx1:cx2]
        if crop_arr.size == 0 or crop_mask.size == 0:
            return self._crop(image, crop_bbox)
        if self._mask_is_unusable(crop_mask, max(1.0, float((x2 - x1) * (y2 - y1)))):
            return self._crop(image, crop_bbox)

        canvas = self._background_canvas(crop_arr.shape)
        masked = crop_arr * crop_mask[:, :, None] + canvas * (1 - crop_mask[:, :, None])
        return Image.fromarray(masked.astype(np.uint8), mode="RGB")

    @staticmethod
    def _select_sam_mask(masks: np.ndarray, scores: np.ndarray, box: np.ndarray) -> int:
        x1, y1, x2, y2 = [int(round(float(value))) for value in box]
        box_area = max(1.0, float((x2 - x1) * (y2 - y1)))
        best_index = 0
        best_score = -1.0
        for index, mask in enumerate(masks):
            mask_u8 = mask.astype(np.uint8)
            mask_area = float(mask_u8.sum())
            in_box = float(mask_u8[y1:y2, x1:x2].sum())
            if mask_area <= 0 or in_box <= 0:
                continue
            coverage = in_box / box_area
            outside_ratio = max(0.0, (mask_area - in_box) / mask_area)
            candidate = float(scores[index]) + 0.35 * min(1.0, coverage) - 0.45 * outside_ratio - 0.20 * abs(coverage - 0.65)
            if candidate > best_score:
                best_score = candidate
                best_index = index
        return best_index

    @staticmethod
    def _mask_is_unusable(mask: np.ndarray, box_area: float) -> bool:
        mask_area = float(mask.sum())
        crop_area = float(mask.shape[0] * mask.shape[1])
        if crop_area <= 0 or mask_area <= 0:
            return True
        crop_coverage = mask_area / crop_area
        box_coverage = mask_area / box_area
        return crop_coverage < 0.05 or crop_coverage > 0.95 or box_coverage > 1.35
