# Генерация пустых фонов. Торт в генерацию не попадает - генерируется только сцена.
# Порядок источников: Cloudflare Workers AI (бесплатные нейроны) -> Pollinations (без ключа).
# Все адреса фиксированы в коде, хосты сверяются с белым списком перед запросом.

import base64
import io
import json
import os
import re
import time
import urllib.parse

import requests
from PIL import Image

MODEL = "@cf/black-forest-labs/flux-1-schnell"
ALLOWED_HOSTS = {"api.cloudflare.com", "image.pollinations.ai"}
ACCOUNT_ID_RE = re.compile(r"^[a-f0-9]{32}$")

BACKGROUND_SUFFIX = (
    ", empty scene with a clear empty space in the center of the table, "
    "no cake, no food, no objects in the center, soft natural window light, "
    "professional food photography background, photorealistic"
)


def _check_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
        raise ValueError("URL host is not in the allowlist")
    return url


def cloudflare_background(prompt: str, size: int = 1024) -> Image.Image:
    token = os.getenv("CLOUDFLARE_API_TOKEN", "")
    account = os.getenv("CLOUDFLARE_ACCOUNT_ID", "")
    if not token:
        raise RuntimeError("Cloudflare token is missing")
    if not ACCOUNT_ID_RE.match(account):
        raise RuntimeError("Cloudflare account id has wrong format")

    url = _check_url(
        "https://api.cloudflare.com/client/v4/accounts/"
        f"{account}/ai/run/{urllib.parse.quote(MODEL, safe='@/')}"
    )
    resp = requests.post(
        url,
        headers={"Authorization": f"Bearer {token}"},
        # Схема flux-1-schnell в Workers AI принимает только prompt, steps и seed.
        # Размер кадра задает сама модель, width и height API отклоняет с ошибкой 5006.
        json={
            "prompt": prompt + BACKGROUND_SUFFIX,
            "steps": 4,
        },
        timeout=120,
        allow_redirects=False,
    )
    resp.raise_for_status()
    raw = resp.content
    # Workers AI может отдать картинку сырым телом или JSON с base64 в result.image.
    if raw.lstrip().startswith(b"{"):
        payload = json.loads(raw.decode("utf-8", errors="strict"))
        encoded = (payload.get("result") or {}).get("image", "")
        if not encoded:
            raise RuntimeError(f"Cloudflare returned no image: {str(payload)[:300]}")
        if encoded.startswith("data:"):
            encoded = encoded.split(",", 1)[1]
        raw = base64.b64decode(encoded)
    return Image.open(io.BytesIO(raw)).convert("RGB")


def pollinations_background(prompt: str, size: int = 1024) -> Image.Image:
    full = urllib.parse.quote((prompt + BACKGROUND_SUFFIX)[:500])
    url = _check_url(
        "https://image.pollinations.ai/prompt/"
        f"{full}?width={size}&height={size}&nologo=true&seed={int(time.time()) % 100000}"
    )
    resp = requests.get(
        url,
        timeout=180,
        headers={"User-Agent": "cake-photo-bot/0.1"},
        allow_redirects=False,
    )
    resp.raise_for_status()
    return Image.open(io.BytesIO(resp.content)).convert("RGB")


def make_background(prompt: str) -> Image.Image:
    """Основной путь - Cloudflare, запасной - Pollinations без ключа."""
    try:
        return cloudflare_background(prompt)
    except Exception:
        return pollinations_background(prompt)
