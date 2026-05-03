from pathlib import Path

import open_clip
import torch
import torch.nn.functional as F
from PIL import Image


class ClipEncoder:
    def __init__(
        self,
        model_name: str = "ViT-B-32",
        pretrained: str = "openai",
        weights_path: str | None = None,
        device: str = "cpu",
    ):
        self.device = device
        if weights_path:
            weights = Path(weights_path)
            if not weights.exists():
                raise FileNotFoundError(f"CLIP weights not found: {weights}")
        else:
            weights = None

        try:
            self.model, _, self.preprocess = open_clip.create_model_and_transforms(
                model_name,
                pretrained=pretrained if weights is None else None,
                device=device,
            )
        except RuntimeError as exc:
            raise RuntimeError(
                "Failed to load CLIP pretrained weights. First run needs network access "
                "or a cached Hugging Face/open_clip checkpoint."
            ) from exc

        if weights is not None:
            checkpoint = torch.load(weights, map_location=device)
            state_dict = checkpoint.get("state_dict", checkpoint) if isinstance(checkpoint, dict) else checkpoint
            self.model.load_state_dict(state_dict)

        self.model.eval()

    def encode(self, image: str | Image.Image) -> list[float]:
        if isinstance(image, str):
            path = Path(image)
            if not path.exists():
                raise FileNotFoundError(f"Image not found: {path}")
            image = Image.open(path).convert("RGB")

        image_tensor = self.preprocess(image).unsqueeze(0).to(self.device)

        with torch.no_grad():
            embedding = self.model.encode_image(image_tensor)
            embedding = F.normalize(embedding, dim=-1)

        return embedding.squeeze(0).cpu().tolist()

    def encode_batch(self, images: list[str | Image.Image]) -> list[list[float]]:
        pil_images = []
        for image in images:
            if isinstance(image, str):
                path = Path(image)
                if not path.exists():
                    raise FileNotFoundError(f"Image not found: {path}")
                pil_images.append(Image.open(path).convert("RGB"))
            else:
                pil_images.append(image)

        image_tensors = torch.stack([self.preprocess(image) for image in pil_images]).to(self.device)

        with torch.no_grad():
            embeddings = self.model.encode_image(image_tensors)
            embeddings = F.normalize(embeddings, dim=-1)

        return embeddings.cpu().tolist()

    def similarity(self, image_a: str | Image.Image, image_b: str | Image.Image) -> float:
        embedding_a = torch.tensor(self.encode(image_a))
        embedding_b = torch.tensor(self.encode(image_b))
        return round(float(F.cosine_similarity(embedding_a, embedding_b, dim=0)), 4)
