"""CPU inference adapter for a locally provisioned OpenCLIP model."""
from functools import lru_cache

MODEL = "ViT-B-32"
PONDERI = "laion2b_s34b_b79k"


@lru_cache(maxsize=1)
def _model():
    import open_clip
    net, _, transform = open_clip.create_model_and_transforms(MODEL, pretrained=PONDERI, device="cpu")
    return net.eval(), transform, open_clip.get_tokenizer(MODEL)


def vectori_text(texts):
    import torch
    net, _, tokenize = _model()
    with torch.inference_mode():
        return net.encode_text(tokenize(texts), normalize=True).float().cpu().numpy()


def vectori_imagine(images):
    import torch
    net, transform, _ = _model()
    batch = torch.stack([transform(image) for image in images])
    with torch.inference_mode():
        return net.encode_image(batch, normalize=True).float().cpu().numpy()
