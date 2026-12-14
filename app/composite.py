# Точный монтаж: настоящий торт с прозрачным слоем сажается на фон.
# Торт генеративно НЕ перерисовывается, поэтому картинка на 100% соответствует изделию.

import os

from PIL import Image, ImageFilter, ImageEnhance


def cut_out(image: Image.Image) -> Image.Image:
    """Вырезать главный объект в RGBA с прозрачным фоном. rembg, бесплатно и локально.

    Модель задается env REMBG_MODEL: по умолчанию тяжелая и качественная, для Render
    free 512 МБ лучше легкая u2net - влезет в память инстанса при фолбэке.
    """
    from rembg import new_session, remove

    model = os.getenv("REMBG_MODEL", "").strip()
    if model:
        return remove(image.convert("RGB"), session=new_session(model))
    return remove(image.convert("RGB"))


def trim_transparent(image: Image.Image, padding: int = 6) -> Image.Image:
    """Обрезать прозрачные поля вырезанного объекта по его реальному контуру.

    Без этого размер и позиция торта зависят от пустых краев исходного фото.
    """
    rgba = image.convert("RGBA")
    bbox = rgba.getchannel("A").getbbox()
    if bbox is None:
        return rgba
    left = max(0, bbox[0] - padding)
    upper = max(0, bbox[1] - padding)
    right = min(rgba.width, bbox[2] + padding)
    lower = min(rgba.height, bbox[3] + padding)
    return rgba.crop((left, upper, right, lower))


def _soft_shadow(size: tuple[int, int], radius: int = 40) -> Image.Image:
    shadow = Image.new("RGBA", size, (0, 0, 0, 0))
    px = shadow.load()
    cx, cy = size[0] / 2, size[1] / 2
    for y in range(size[1]):
        for x in range(size[0]):
            dx = (x - cx) / (size[0] / 2)
            dy = (y - cy) / (size[1] / 2)
            d = (dx * dx + dy * dy) ** 0.5
            alpha = int(80 * max(0.0, 1.0 - d) ** 1.5)
            px[x, y] = (0, 0, 0, alpha)
    return shadow.filter(ImageFilter.GaussianBlur(radius))


def place_on_background(
    cut: Image.Image,
    background: Image.Image,
    *,
    width_fraction: float = 0.78,
    bottom_margin_fraction: float = 0.06,
    brightness: float = 1.0,
) -> Image.Image:
    """Посадить вырезанный торт в центр низа фона, добавить мягкую тень.

    Торг сохраняется в исходных пикселях с альфа-каналом: меняется только подложка.
    """
    bg = background.convert("RGBA").copy()
    cut = trim_transparent(cut)
    cw = int(bg.width * width_fraction)
    scale = cw / cut.width
    ch = int(cut.height * scale)
    cake = cut.resize((cw, ch), Image.LANCZOS)
    if brightness != 1.0:
        cake = ImageEnhance.Brightness(cake).enhance(brightness)

    x = (bg.width - cw) // 2
    y = bg.height - ch - int(bg.height * bottom_margin_fraction)

    shadow_h = max(12, int(ch * 0.08))
    shadow = _soft_shadow((cw, shadow_h), radius=max(8, shadow_h // 2))
    bg.alpha_composite(shadow, (x, y + ch - shadow_h // 2))
    bg.alpha_composite(cake, (x, y))
    return bg.convert("RGB")


def crop_to_format(image: Image.Image, ratio_w: int, ratio_h: int) -> Image.Image:
    """Аккуратно обрезать кадр к нужному соотношению сторон под пост или сторис."""
    target = ratio_w / ratio_h
    w, h = image.size
    current = w / h
    if current > target:
        new_w = int(h * target)
        left = (w - new_w) // 2
        box = (left, 0, left + new_w, h)
    else:
        new_h = int(w / target)
        top = max(0, (h - new_h) // 3)
        box = (0, top, w, top + new_h)
    return image.crop(box)


FORMATS = {
    "post_4x5": (4, 5),
    "square_1x1": (1, 1),
    "story_9x16": (9, 16),
}


def crop_focus(
    image: Image.Image,
    ratio_w: int,
    ratio_h: int,
    focus_x: float = 0.5,
    focus_y: float = 0.62,
) -> Image.Image:
    """Кадрировать вокруг точки фокуса - торт обычно в нижней половине кадра."""
    target = ratio_w / ratio_h
    w, h = image.size
    current = w / h
    if current > target:
        new_w = int(h * target)
        new_h = h
        center_x = int(w * focus_x)
        left = min(max(0, center_x - new_w // 2), w - new_w)
        return image.crop((left, 0, left + new_w, new_h))
    new_h = int(w / target)
    center_y = int(h * focus_y)
    top = min(max(0, center_y - new_h // 2), h - new_h)
    return image.crop((0, top, w, top + new_h))


def enhance_image(image: Image.Image) -> Image.Image:
    """Мягкая фотоулучшение оригинала перед точным монтажом: цвет, контраст, резкость."""
    out = image.convert("RGB")
    out = ImageEnhance.Color(out).enhance(1.08)
    out = ImageEnhance.Contrast(out).enhance(1.05)
    out = ImageEnhance.Sharpness(out).enhance(1.5)
    out = ImageEnhance.Brightness(out).enhance(1.03)
    return out


def compose_collage(
    first: Image.Image, second: Image.Image, gap: int = 12
) -> Image.Image:
    """Горизонтальный коллаж из двух кадров одной высоты: изделие и разрез рядом."""
    a = first.convert("RGB")
    b = second.convert("RGB")
    b = b.resize((int(b.width * a.height / b.height), a.height), Image.LANCZOS)
    canvas = Image.new("RGB", (a.width + b.width + gap * 3, a.height), (255, 255, 255))
    canvas.paste(a, (gap, 0))
    canvas.paste(b, (gap * 2 + a.width, 0))
    return canvas


FONT_CANDIDATES = [
    r"C:/Windows/Fonts/segoeuib.ttf",
    r"C:/Windows/Fonts/arialbd.ttf",
    r"C:/Windows/Fonts/segoeui.ttf",
    r"C:/Windows/Fonts/arial.ttf",
]


def _load_font(size: int):
    from PIL import ImageFont

    for path in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except Exception:
        return ImageFont.load_default()


def add_text_overlay(image: Image.Image, text: str) -> Image.Image:
    """Подпись для сторис: затемненная полоса снизу и белый текст по центру."""
    from PIL import ImageDraw

    base = image.convert("RGBA").copy()
    band_h = int(base.height * 0.26)
    overlay = Image.new("RGBA", (base.width, band_h), (0, 0, 0, 0))
    px = overlay.load()
    for y in range(band_h):
        alpha = int(165 * (y / band_h) ** 1.4)
        for x in range(base.width):
            px[x, y] = (8, 6, 10, alpha)
    base.alpha_composite(overlay, (0, base.height - band_h))

    draw = ImageDraw.Draw(base)
    font_size = max(22, base.width // 17)
    font = _load_font(font_size)
    max_w = int(base.width * 0.86)
    lines: list[str] = []
    for chunk in text.split("\n"):
        words = chunk.split()
        line = ""
        for word in words:
            trial = (line + " " + word).strip()
            if draw.textlength(trial, font=font) <= max_w or not line:
                line = trial
            else:
                lines.append(line)
                line = word
        if line:
            lines.append(line)
    lines = lines[:4]
    line_h = int(font_size * 1.45)
    total_h = line_h * len(lines)
    y = base.height - band_h + max(0, (band_h - total_h) // 2)
    for line in lines:
        w = draw.textlength(line, font=font)
        draw.text(((base.width - w) / 2, y), line, font=font, fill=(255, 255, 255, 255))
        y += line_h
    return base.convert("RGB")
