from __future__ import annotations

from pathlib import Path

import torch
import torch.nn.functional as F
from PIL import Image


class DinoEncoder:
    """DINOv2 image encoder with the same public shape as ClipEncoder.

    This module is intentionally isolated from the pipeline so the CV service
    can switch between CLIP and DINO without changing the backend API.
    """

    def __init__(
        self,
        model_name: str = "facebook/dinov2-base",
        weights_path: str | None = None,
        device: str = "cpu",
        local_files_only: bool = False,
    ) -> None:
        self.device = device
        try:
            from transformers import AutoImageProcessor, AutoModel
        except ImportError as exc:
            raise ImportError(
                "DINO backend requires transformers. Install it with: "
                "pip install transformers"
            ) from exc

        try:
            self.processor = AutoImageProcessor.from_pretrained(
                model_name,
                local_files_only=local_files_only,
            )
            self.model = AutoModel.from_pretrained(
                model_name,
                local_files_only=local_files_only,
            )
        except OSError as exc:
            fallback_dir = self._local_snapshot_dir(model_name)
            if fallback_dir is not None:
                self.processor = AutoImageProcessor.from_pretrained(
                    str(fallback_dir),
                    local_files_only=True,
                )
                self.model = AutoModel.from_pretrained(
                    str(fallback_dir),
                    local_files_only=True,
                )
            else:
                raise RuntimeError(
                    f"Failed to load DINO model `{model_name}`. Download it once with "
                    "network access, or point dino.inference.model to a local cached model directory."
                ) from exc

        if weights_path:
            weights = Path(weights_path)
            if not weights.exists():
                raise FileNotFoundError(f"DINO weights not found: {weights}")
            checkpoint = torch.load(weights, map_location=device)
            state_dict = checkpoint.get("state_dict", checkpoint) if isinstance(checkpoint, dict) else checkpoint
            self.model.load_state_dict(state_dict)

        self.model.to(device)
        self.model.eval()

    @staticmethod
    def _local_snapshot_dir(model_name: str) -> Path | None:
        model_path = Path(model_name)
        if model_path.exists():
            return model_path

        repo_dir = Path.home() / ".cache" / "huggingface" / "hub" / f"models--{model_name.replace('/', '--')}"
        refs_main = repo_dir / "refs" / "main"
        if refs_main.exists():
            snapshot = (repo_dir / "snapshots" / refs_main.read_text(encoding="utf-8").strip())
            if snapshot.exists():
                return snapshot

        snapshots_dir = repo_dir / "snapshots"
        if snapshots_dir.exists():
            candidates = sorted((path for path in snapshots_dir.iterdir() if path.is_dir()), reverse=True)
            if candidates:
                return candidates[0]
        return None

    def _load_image(self, image: str | Image.Image) -> Image.Image:
        if isinstance(image, str):
            path = Path(image)
            if not path.exists():
                raise FileNotFoundError(f"Image not found: {path}")
            return Image.open(path).convert("RGB")
        return image.convert("RGB")

    def encode(self, image: str | Image.Image) -> list[float]:
        return self.encode_batch([image])[0]

    def encode_batch(self, images: list[str | Image.Image]) -> list[list[float]]:
        pil_images = [self._load_image(image) for image in images]
        inputs = self.processor(images=pil_images, return_tensors="pt")
        inputs = {key: value.to(self.device) for key, value in inputs.items()}

        with torch.no_grad():
            outputs = self.model(**inputs)
            if getattr(outputs, "pooler_output", None) is not None:
                embeddings = outputs.pooler_output
            else:
                embeddings = outputs.last_hidden_state[:, 0]
            embeddings = F.normalize(embeddings, dim=-1)

        return embeddings.cpu().tolist()

    def similarity(self, image_a: str | Image.Image, image_b: str | Image.Image) -> float:
        embedding_a = torch.tensor(self.encode(image_a))
        embedding_b = torch.tensor(self.encode(image_b))
        return round(float(F.cosine_similarity(embedding_a, embedding_b, dim=0)), 4)
