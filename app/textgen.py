# Текст поста: сначала шаблон - он работает всегда и ничего не выдумывает.
# Если в .env есть GEMINI_API_KEY, шаблон улучшается текстовой моделью Gemini.

import os
import urllib.parse

import requests

ALLOWED_HOSTS = {"generativelanguage.googleapis.com"}
GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-2.5-flash-lite"]


def template_caption(details: str) -> str:
    details = details.strip()
    title = details if details else "Новый торт на заказ"
    return (
        f"🎂 {title}\n\n"
        "✨ Нежная текстура, натуральные ингредиенты и аккуратный декор - "
        "такой десерт хочется рассматривать, а потом пробовать 💛\n\n"
        "📩 Для заказа напишите мне в личные сообщения: "
        "подскажу начинки, вес и свободные даты 💌\n\n"
        "#тортназаказ #домашнийкондитер #торт #десертназаказ #кондитерская #сладкийстол"
    )


def _gemini_caption(details: str, api_key: str) -> str | None:
    prompt = (
        "Напиши короткий продающий пост на русском для домашнего кондитера. "
        f"Дано от кондитера одной строкой: {details}. "
        "Не придумывай вес, цену и состав, которых нет в исходной строке. "
        "Тон теплый, без пафоса. В конце 5-8 хэштегов. Только текст поста, без пояснений."
    )
    for model in GEMINI_MODELS:
        url = (
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"{urllib.parse.quote(model)}:generateContent"
        )
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in ALLOWED_HOSTS:
            continue
        try:
            resp = requests.post(
                url,
                params={"key": api_key},
                json={"contents": [{"parts": [{"text": prompt}]}]},
                timeout=60,
            )
            if resp.status_code != 200:
                continue
            data = resp.json()
            text = (
                data["candidates"][0]["content"]["parts"][0]["text"]
            ).strip()
            if text:
                return text
        except Exception:
            continue
    return None


def make_caption(details: str) -> str:
    """Собрать текст поста: Gemini при наличии ключа, иначе надежный шаблон."""
    api_key = os.getenv("GEMINI_API_KEY", "")
    if api_key and len(api_key) >= 20:
        generated = _gemini_caption(details, api_key)
        if generated:
            return generated
    return template_caption(details)
