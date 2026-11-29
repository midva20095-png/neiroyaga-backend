"""Поля Kling 2.1 ровно как в документации Братухи."""

TEXT_MODEL = "kling/v2-1-master-text-to-video"
IMAGE_MASTER = "kling/v2-1-master-image-to-video"
STANDARD = "kling/v2-1-standard"
PRO = "kling/v2-1-pro"
ASPECTS = ("16:9", "9:16", "1:1")


def build_input(kmodel, prompt, image_url=None, tail_url=None, aspect=None, duration=None):
    """Собирает input для tool kling-2-1. Лишние поля не кладёт: из-за них API отвечает ошибкой."""
    model = kmodel or ""
    if model == "master":
        model = IMAGE_MASTER if image_url else TEXT_MODEL
    if model == TEXT_MODEL and image_url:
        model = IMAGE_MASTER
    image_mode = model != TEXT_MODEL
    if image_mode and not image_url:
        raise ValueError("Для этого Kling нужно фото")
    text = " ".join(str(prompt or "").split())
    if len(text) < 2:
        text = "Плавное естественное движение, мягкая камера"
    dur = "10" if int(duration or 5) >= 10 else "5"
    fields = {
        "mode": "image" if image_mode else "text",
        "model": model,
        "prompt": text[:5000],
        "duration": dur,
        "cfg_scale": 0.5,
    }
    if image_mode:
        fields["image_url"] = image_url
        if tail_url and model == PRO:
            fields["tail_image_url"] = tail_url
    else:
        fields["aspect_ratio"] = aspect if aspect in ASPECTS else "16:9"
    return fields
