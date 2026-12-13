# Персональные настройки пользователя бота с сохранением в JSON на диске.
# Структура: {user_id: {ключ: значение}}. Дефолты заданы ниже.

import json
from pathlib import Path

STORE_PATH = Path(__file__).resolve().parent.parent / "data" / "settings.json"

DEFAULTS = {
    "format": "none",     # формат, который бот сам присылает после результата
    "light": "natural",   # natural | warm | bright - характер света
}

CYCLES = {
    "format": ["none", "post_4x5", "square_1x1", "story_9x16"],
    "light": ["natural", "warm", "bright"],
}


def _load_all() -> dict:
    try:
        return json.loads(STORE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_all(data: dict) -> None:
    STORE_PATH.parent.mkdir(exist_ok=True)
    STORE_PATH.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def get_settings(user_id: int) -> dict:
    merged = dict(DEFAULTS)
    merged.update(_load_all().get(str(user_id), {}))
    return merged


def cycle_setting(user_id: int, key: str) -> dict:
    data = _load_all()
    current = {**DEFAULTS, **data.get(str(user_id), {})}
    options = CYCLES[key]
    idx = options.index(current[key]) if current[key] in options else 0
    current[key] = options[(idx + 1) % len(options)]
    data[str(user_id)] = current
    _save_all(data)
    return current
