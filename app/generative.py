# Генеративная правка фото через бесплатный Cloudflare Workers AI.
# Модель: @cf/black-forest-labs/flux-2-klein-4b в режиме img2img.
# Вход подается multipart-полем input_image_0, картинка обязана быть меньше 512x512.
# Выход задается парой width/height по пропорциям оригинала (те же 4 тайла - та же цена).
# Лимит бесплатного плана: 10 000 нейронов в день, одна правка 768x1024 - около 110 нейронов.
# Никакой Pollinations и пыльцы здесь больше нет.

import base64
import io
import json
import os
import re
import urllib.parse

import requests
from PIL import Image

MODEL = "@cf/black-forest-labs/flux-2-klein-4b"
ALLOWED_HOSTS = {"api.cloudflare.com"}
ACCOUNT_ID_RE = re.compile(r"^[a-f0-9]{32}$")

KEEP_EXACTLY = (
    "Keep the cake and everything on it EXACTLY as in the original photo: "
    "identical shape and proportions, the same cream color and texture, "
    "every decoration in its original place. "
    "CRITICAL: preserve any skewers, sticks, toppers and hanging photo garlands "
    "inserted into the cake - they must stay upright, fully visible and unchanged. "
    "Preserve any writing or text on the cake exactly: same letters, same positions, fully readable. "
    "Decorations on the side of the cake stay on the side - never move them to the top. "
    "Do not remove, add, move or redesign anything on or in the cake. "
    "The cake stays upright with its top facing up - never rotate, tilt or lay the cake on its side."
)

STRICT_INSTRUCTION = (
    "Replace ONLY the background behind and below the cake stand with {scene}. "
    "Keep the exact same camera angle, framing and orientation as the original photo. "
    + KEEP_EXACTLY
    + " Change nothing about the cake, its stand and its decorations at all - only the room, "
    "wall and surface around them change. Same lighting direction as the original photo. "
    "Photorealistic professional food photography."
)


def _check_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError("URL host is not in the allowlist")
    return url


def _output_size(width: int, height: int) -> tuple[int, int]:
    """Выход 768x1024 / 1024x1024 / 1024x768 по пропорциям оригинала - всегда 4 тайла."""
    if height >= width * 1.15:
        return 768, 1024
    if width >= height * 1.15:
        return 1024, 768
    return 1024, 1024


def generative_edit(source: Image.Image, scene_prompt: str, strict: bool = True) -> Image.Image:
    """Отредактировать фото торта под сцену на бесплатном Cloudflare Workers AI.

    Параметр strict сохранен для совместимости вызовов бота: на Cloudflare всегда
    применяется строгая инструкция, потому что она лучше всего сохраняет декор.
    """
    token = os.getenv("CLOUDFLARE_API_TOKEN", "")
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
    if not token:
        raise RuntimeError("CLOUDFLARE_API_TOKEN is missing")
    if not ACCOUNT_ID_RE.match(account):
        raise RuntimeError("CLOUDFLARE_ACCOUNT_ID has wrong format")

    url = _check_url(
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account}/ai/run/{urllib.parse.quote(MODEL, safe='@/')}"
    )

    ref = source.convert("RGB").copy()
    ref.thumbnail((512, 512), Image.LANCZOS)
    buf = io.BytesIO()
    ref.save(buf, format="JPEG", quality=92)

    out_w, out_h = _output_size(source.width, source.height)
    prompt = STRICT_INSTRUCTION.format(scene=scene_prompt)
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}"},
        data={"prompt": prompt, "width": str(out_w), "height": str(out_h)},
        files={"input_image_0": ("photo.jpg", buf.getvalue(), "image/jpeg")},
        timeout=300,
        allow_redirects=False,
    )
    resp.raise_for_status()
    payload = json.loads(resp.content.decode("utf-8", errors="strict"))
    encoded = (payload.get("result") or {}).get("image", "")
    if not encoded:
        raise RuntimeError(f"Cloudflare returned no image: {str(payload)[:300]}")
    if encoded.startswith("data:"):
        encoded = encoded.split(",", 1)[1]
    return Image.open(io.BytesIO(base64.b64decode(encoded))).convert("RGB")
