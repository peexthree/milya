# Приватный Telegram-бот кондитера. Только ИИ-обработка фото.
# Сценарий: фото торта -> случайная сцена, идеи от бота или свой фон словами -> готовая картинка.
# Промпты запрещают модели трогать сам торт: декор, гирлянды, топперы и надписи сохраняются.

import asyncio
import io
import logging
import os
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)
from dotenv import load_dotenv
from PIL import Image, ImageOps

from .backgrounds import make_background
from .composite import (
    FORMATS,
    add_text_overlay,
    compose_collage,
    crop_focus,
    cut_out,
    place_on_background,
)
from .generative import generative_edit
from .settings_store import cycle_setting, get_settings
from .textgen import make_caption

load_dotenv()

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("cake-photo-bot")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
ALLOWED = {
    int(x) for x in os.getenv("ALLOWED_USER_IDS", "").replace(" ", "").split(",") if x
}

ROOT = Path(__file__).resolve().parent.parent
DEBUG_DIR = ROOT / "tests_out"
HISTORY_DIR = ROOT / "data" / "history"
DEBUG_DIR.mkdir(exist_ok=True)
HISTORY_DIR.mkdir(parents=True, exist_ok=True)

# Сцены бота: описаниями пользуется модель, жена видит только кнопки выбора идеи.
SCENES = [
    ("studio", "☀️ Светлая студия у окна", "bright airy photo studio by a large window, white seamless backdrop, soft daylight, clean light wooden table surface"),
    ("party", "🎉 Праздничный стол с шарами", "elegant birthday party table, pastel balloons soft bokeh in the far background, festive but calm"),
    ("cafe", "☕ Уютное кафе", "cozy cafe window table, warm morning light, blurred interior behind, cup of coffee far in the background"),
    ("marble", "🤍 Мрамор и минимализм", "white marble tabletop, minimalist bakery surface, gentle shadows, lots of clean empty space"),
    ("pink", "🌸 Нежно-розовая нежность", "soft pink dessert table, tender pastel tones, delicate floral bokeh far behind"),
    ("kids", "🧸 Детский праздник", "cheerful kids birthday table, colorful but tasteful decorations softly blurred behind"),
    ("newyear", "🎄 Новогодняя сказка", "festive winter table, soft golden bokeh lights and pine branches at the edges, empty center"),
    ("garden", "🌿 Летний сад", "summer garden table in soft greenery, dappled sunlight, fresh airy mood"),
]
SCENE_BY_ID = {sid: (label, prompt) for sid, label, prompt in SCENES}

ENHANCE_SCENE = (
    "the same place and table, cleaned up and tidy, remove random objects and "
    "clutter in the background, warmer professional light, keep everything else"
)
LIGHT_PROMPT = {
    "natural": "",
    "warm": ", warm golden light, cozy atmosphere",
    "bright": ", bright airy daylight, clean fresh light",
}

WELCOME_TEXT = (
    "Привет! 👋 Я ваш личный ИИ-фотограф для тортов 🎂\n\n"
    "✨ Присылаете фото - я делаю студийную картинку: фон, свет, тени и перспектива\n"
    "🎲 Случайная красивая сцена, 💡 идеи от меня или 💬 ваш фон своими словами\n"
    "🛡️ Гирлянды, топперы, декор и надписи на торте не трогаю - это мое железное правило\n"
    "📐 Кадры для поста и сторис, подпись, коллаж и текст поста - все кнопками ниже\n\n"
    "📸 Пришлите фото торта - лучше файлом, без сжатия 💌"
)

MAIN_MENU_TEXT = (
    "🏠 Главное меню\n\n"
    "Выберите действие кнопками ниже 👇\n"
    "Чтобы начать - нажмите «Обработать фото» 📸 и пришлите фото торта 💌"
)


class Flow(StatesGroup):
    waiting_custom_prompt = State()
    waiting_collage_second = State()
    waiting_overlay_text = State()
    waiting_caption_details = State()


@dataclass
class Job:
    source_jpeg: bytes | None = None
    cut: Image.Image | None = None
    result: Image.Image | None = None
    last_prompt: str | None = None
    last_strict: bool = False
    last_scene_id: str | None = None
    proposal_ids: list[str] = field(default_factory=list)


JOBS: dict[int, Job] = {}
router = Router()
_RNG = secrets.SystemRandom()


def allowed(message: Message) -> bool:
    return message.from_user is not None and message.from_user.id in ALLOWED


def is_allowed_id(user_id: int) -> bool:
    return user_id in ALLOWED


def save_debug(name: str, image: Image.Image) -> None:
    try:
        copy = image.convert("RGB")
        copy.thumbnail((1400, 1400))
        copy.save(DEBUG_DIR / name, quality=90)
    except Exception:
        log.exception("debug save failed: %s", name)


def save_history(user_id: int, image: Image.Image) -> None:
    try:
        path = HISTORY_DIR / f"{user_id}_{int(time.time())}.jpg"
        image.convert("RGB").save(path, quality=92)
        files = sorted(HISTORY_DIR.glob(f"{user_id}_*.jpg"))
        for old in files[:-25]:
            old.unlink(missing_ok=True)
    except Exception:
        log.exception("history save failed")


def last_history_file(user_id: int) -> Path | None:
    files = sorted(HISTORY_DIR.glob(f"{user_id}_*.jpg"))
    return files[-1] if files else None


# ---------- Клавиатуры ----------

BTN_NEW_PHOTO = "📸 Новое фото"
BTN_MENU = "🏠 Меню"
BTN_BACK = "↩️ Назад"
BTN_GUIDE = "📖 Гайд"
BTN_SETTINGS = "⚙️ Настройки"
BTN_LAST = "🖼 Последний результат"
BTN_HELP = "❓ Помощь"
REPLY_BUTTONS = {BTN_NEW_PHOTO, BTN_MENU, BTN_BACK, BTN_GUIDE, BTN_SETTINGS, BTN_LAST, BTN_HELP}


def bottom_keyboard() -> ReplyKeyboardMarkup:
    """Постоянная нижняя панель навигации - видна всегда, в любом состоянии диалога."""
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=BTN_NEW_PHOTO), KeyboardButton(text=BTN_MENU)],
            [KeyboardButton(text=BTN_GUIDE), KeyboardButton(text=BTN_SETTINGS)],
            [KeyboardButton(text=BTN_LAST), KeyboardButton(text=BTN_HELP), KeyboardButton(text=BTN_BACK)],
        ],
        resize_keyboard=True,
        is_persistent=True,
    )


def main_menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="📸 Обработать фото", callback_data="menu:new")],
            [
                InlineKeyboardButton(text="📖 Гайд", callback_data="menu:guide"),
                InlineKeyboardButton(text="⚙️ Настройки", callback_data="menu:settings"),
            ],
            [InlineKeyboardButton(text="🖼 Последний результат", callback_data="menu:last")],
        ]
    )


def guide_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📸 Фото", callback_data="guide:photo"),
                InlineKeyboardButton(text="🎨 Как делается", callback_data="guide:modes"),
            ],
            [
                InlineKeyboardButton(text="📐 Форматы", callback_data="guide:formats"),
                InlineKeyboardButton(text="⚙️ Настройки", callback_data="guide:settings"),
            ],
            [
                InlineKeyboardButton(text="💡 Советы", callback_data="guide:tips"),
                InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main"),
            ],
            [InlineKeyboardButton(text="↩️ Разделы гайда", callback_data="guide:main")],
        ]
    )


def choice_keyboard() -> InlineKeyboardMarkup:
    """Главный выбор после фото: случайная сцена, идеи бота, свой фон или улучшение."""
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="🎲 Сделай красиво - случайная сцена", callback_data="scene:random")],
            [InlineKeyboardButton(text="💡 Предложи идеи", callback_data="scene:ideas")],
            [InlineKeyboardButton(text="💬 Опишу фон сама", callback_data="scene:custom")],
            [InlineKeyboardButton(text="🪄 Улучшить фото без смены фона", callback_data="scene:enhance")],
            [
                InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main"),
                InlineKeyboardButton(text="📸 Новое фото", callback_data="menu:new"),
            ],
        ]
    )


def ideas_keyboard(scene_ids: list[str]) -> InlineKeyboardMarkup:
    rows = [
        [InlineKeyboardButton(text=SCENE_BY_ID[sid][0], callback_data=f"scene:pick:{sid}")]
        for sid in scene_ids
    ]
    rows.append(
        [
            InlineKeyboardButton(text="🎲 Случайную", callback_data="scene:random"),
            InlineKeyboardButton(text="💬 Свой вариант", callback_data="scene:custom"),
        ]
    )
    rows.append(
        [
            InlineKeyboardButton(text="↩️ Назад", callback_data="scene:back"),
            InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def format_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="📌 Пост 4:5", callback_data="fmt:post_4x5"),
                InlineKeyboardButton(text="🤳 Сторис 9:16", callback_data="fmt:story_9x16"),
            ],
            [
                InlineKeyboardButton(text="⬜ Квадрат 1:1", callback_data="fmt:square_1x1"),
                InlineKeyboardButton(text="🔁 Еще вариант", callback_data="fmt:again"),
            ],
            [
                InlineKeyboardButton(text="🎂 Текст поста", callback_data="fmt:caption"),
                InlineKeyboardButton(text="✍️ Подпись на фото", callback_data="fmt:overlay"),
            ],
            [
                InlineKeyboardButton(text="🖼 Коллаж с разрезом", callback_data="fmt:collage"),
                InlineKeyboardButton(text="🎨 Новая сцена", callback_data="fmt:back"),
            ],
            [InlineKeyboardButton(text="💾 Скачать файлом без сжатия", callback_data="fmt:file")],
            [
                InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main"),
                InlineKeyboardButton(text="📸 Новое фото", callback_data="menu:new"),
            ],
        ]
    )


SETTING_TITLES = {
    "format": "📐 Формат после результата",
    "light": "☀️ Свет",
}
SETTING_VALUES = {
    "format": {
        "none": "Не присылать",
        "post_4x5": "📌 Пост 4:5",
        "square_1x1": "⬜ Квадрат 1:1",
        "story_9x16": "🤳 Сторис 9:16",
    },
    "light": {"natural": "Естественный", "warm": "Теплый", "bright": "Светлый чистый"},
}


def setting_value_text(key: str, value: str) -> str:
    return SETTING_VALUES.get(key, {}).get(value, value)


def settings_text(user_id: int) -> str:
    s = get_settings(user_id)
    lines = ["⚙️ Ваши настройки 💛", "", "Нажмите на строку, чтобы изменить значение по кругу ↻"]
    for key in SETTING_TITLES:
        lines.append(f"{SETTING_TITLES[key]}: {setting_value_text(key, s[key])}")
    lines.append("")
    lines.append("Сохраняется само ✨ Возврат в меню - кнопка ниже 🏠")
    return "\n".join(lines)


def settings_keyboard(user_id: int) -> InlineKeyboardMarkup:
    s = get_settings(user_id)
    rows = []
    for key in SETTING_TITLES:
        label = f"{SETTING_TITLES[key]}: {setting_value_text(key, s[key])} ↻"
        rows.append([InlineKeyboardButton(text=label, callback_data=f"set:{key}")])
    rows.append([InlineKeyboardButton(text="🏠 Меню", callback_data="menu:main")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


# ---------- Гайды ----------

GUIDES = {
    "main": (
        "📖 Гайд по боту 💌\n\n"
        "Здесь все коротко и по делу ✨\n"
        "Выберите тему кнопками ниже - или просто пришлите фото торта, бот сам проведет по шагам 🎂"
    ),
    "photo": (
        "📸 Как присылать фото\n\n"
        "1️⃣ Выберите «Отправить как файл» - картинка не сожмется и для сторис останется четкой ✨\n"
        "2️⃣ Торт по центру кадра, края не обрезаны, свет спереди или сбоку 💡\n"
        "3️⃣ Руки и лишнее рядом - не страшно, ИИ уберет сам 🪄\n"
        "4️⃣ Одна ветка фото - один торт 🎂 Несколько изделий пришлите по очереди.\n\n"
        "❌ Не подойдут: скриншоты, картинки из интернета и фото, где торт обрезан сверху или снизу."
    ),
    "modes": (
        "🎨 Как делается картинка\n\n"
        "Все рисует ИИ, выбирать шаблоны больше не нужно ✨\n"
        "🎲 Случайная сцена - бот сам придумывает красивую обстановку под фото\n"
        "💡 Предложи идеи - бот показывает три варианта сцены на выбор\n"
        "💬 Напишу сама - описываете фон своими словами, модель делает только его\n"
        "🪄 Улучшить - то же место, но чище, светлее и резче\n\n"
        "🛡️ Железное правило: модель не трогает сам торт - декор, гирлянды, топперы, фотографии на палочках и надписи остаются как в оригинале. Торт не крутится и не наклоняется."
    ),
    "formats": (
        "📐 Форматы после обработки\n\n"
        "📌 Пост 4:5 - вертикальный для ленты, занимает больше экрана\n"
        "⬜ Квадрат 1:1 - вечная классика для сетки профиля\n"
        "🤳 Сторис 9:16 - кадр вокруг торта, а не просто по центру\n"
        "💾 Скачать файлом - оригинал без сжатия, для сторис и печати\n\n"
        "Плюс инструменты: 🔁 еще вариант, ✍️ подпись на сторис, 🖼 коллаж со вторым фото."
    ),
    "settings": (
        "⚙️ Настройки под себя 💛\n\n"
        "📐 Формат после результата - нужный кадр прилетает сам сразу после картинки\n"
        "☀️ Свет - естественный, теплый вечерний или чистый светлый\n\n"
        "Открываются кнопкой «Настройки» в меню или командой /settings."
    ),
    "tips": (
        "💡 Советы для лучшего результата\n\n"
        "☀️ Снимайте у окна днем на чистом столе - исходник решает половину качества\n"
        "🎨 В своем варианте конкретика лучше абстракций: «мрамор, окно слева, ничего лишнего»\n"
        "🔁 Не понравилось - нажмите «Еще вариант» или «Новую сцену», каждый раз новая картинка\n"
        "✍️ Текст на картинке кладет сам бот и без ошибок - так надежнее\n"
        "📖 Команда /help всегда открывает этот гайд"
    ),
}


async def show_guide(message: Message, section: str = "main") -> None:
    await message.answer(GUIDES.get(section, GUIDES["main"]), reply_markup=guide_keyboard())


async def show_settings(message: Message, user_id: int) -> None:
    await message.answer(settings_text(user_id), reply_markup=settings_keyboard(user_id))


# ---------- Рендер ----------


async def render(user_id: int, prompt: str, message: Message, strict: bool = False) -> None:
    job = JOBS.get(user_id)
    if job is None or job.source_jpeg is None:
        await message.answer("📸 Сначала пришлите фото торта - лучше файлом, без сжатия 💌")
        return
    settings = get_settings(user_id)
    full_prompt = prompt + LIGHT_PROMPT.get(settings["light"], "")
    await message.answer("✨ Делаю красоту... это займет до минуты ⏳")
    try:
        source = Image.open(io.BytesIO(job.source_jpeg))
        result = await asyncio.to_thread(generative_edit, source, full_prompt, strict)
    except Exception:
        log.exception("generative render failed for user %s, trying exact fallback", user_id)
        # Бесплатный запасной путь: ИИ недоступен или кончилась пыльца - делаем точным монтажом.
        try:
            await message.answer(
                "ИИ сейчас недоступен 💛 Делаю точным способом - торт останется настоящим 🎯"
            )
            source = Image.open(io.BytesIO(job.source_jpeg))
            if job.cut is None:
                job.cut = await asyncio.to_thread(cut_out, source)
            background = await asyncio.to_thread(make_background, prompt)
            result = await asyncio.to_thread(place_on_background, job.cut, background)
        except Exception:
            log.exception("exact fallback failed for user %s", user_id)
            await message.answer(
                "Ой, не получилось сделать картинку 🙈\n"
                "Нажмите «Еще вариант» или пришлите фото еще раз 🎨"
            )
            return
    job.result = result
    job.last_prompt = prompt
    job.last_strict = strict
    save_debug("last_bot_result.jpg", result)
    save_history(user_id, result)
    buf = io.BytesIO()
    result.save(buf, format="JPEG", quality=92)
    await message.answer_photo(
        BufferedInputFile(buf.getvalue(), filename="cake.jpg"),
        caption="Готово! 🎉\nНиже - форматы и инструменты под картинкой 👇",
        reply_markup=format_keyboard(),
    )
    wanted = settings.get("format", "none")
    if wanted in FORMATS:
        framed = crop_focus(result, *FORMATS[wanted])
        fbuf = io.BytesIO()
        framed.save(fbuf, format="JPEG", quality=92)
        await message.answer_photo(
            BufferedInputFile(fbuf.getvalue(), filename=f"cake_{wanted}.jpg"),
            caption="📐 И ваш формат по умолчанию из настроек 💛",
        )


def pick_random_scene(job: Job) -> tuple[str, str, str]:
    choices = [s for s in SCENES if s[0] != job.last_scene_id] or SCENES
    scene = secrets.choice(choices)
    job.last_scene_id = scene[0]
    return scene


# ---------- Команды и меню ----------

WELCOME_IMAGE = ROOT / "assets" / "welcome.jpg"
MAIN_MENU_IMAGE = ROOT / "assets" / "main_menu.jpg"


async def send_main_menu(message: Message) -> None:
    if MAIN_MENU_IMAGE.exists():
        await message.answer_photo(
            BufferedInputFile(MAIN_MENU_IMAGE.read_bytes(), filename="main_menu.jpg"),
            caption=MAIN_MENU_TEXT[:1024],
            reply_markup=main_menu_keyboard(),
        )
        return
    await message.answer(WELCOME_TEXT, reply_markup=main_menu_keyboard())


@router.message(Command("start"))
async def start(message: Message) -> None:
    if not allowed(message):
        await message.answer("🔒 Этот бот приватный 💛")
        return
    if WELCOME_IMAGE.exists():
        await message.answer_photo(
            BufferedInputFile(WELCOME_IMAGE.read_bytes(), filename="welcome.jpg"),
            caption=WELCOME_TEXT[:1024],
            reply_markup=main_menu_keyboard(),
        )
    else:
        await message.answer(WELCOME_TEXT, reply_markup=main_menu_keyboard())
    await message.answer(
        "⌨️ Панель навигации внизу 👇 Ей можно пользоваться в любой момент 💛",
        reply_markup=bottom_keyboard(),
    )


@router.message(Command("help"))
@router.message(Command("guide"))
async def help_cmd(message: Message) -> None:
    if not allowed(message):
        return
    await show_guide(message)


@router.message(Command("settings"))
async def settings_cmd(message: Message) -> None:
    if not allowed(message):
        return
    await show_settings(message, message.from_user.id)


@router.message(Command("last"))
async def last_cmd(message: Message) -> None:
    if not allowed(message):
        return
    await send_last(message, message.from_user.id)


@router.message(Command("cancel"))
async def cancel_cmd(message: Message, state: FSMContext) -> None:
    if not allowed(message):
        return
    await state.clear()
    await message.answer(
        "Отменила 💛 Пришлите новое фото или откройте меню /start 🏠",
        reply_markup=bottom_keyboard(),
    )


async def send_last(message: Message, user_id: int) -> None:
    path = last_history_file(user_id)
    if path is None:
        await message.answer(
            "Пока нет готовых картинок 🖼 Пришлите фото торта 📸",
            reply_markup=bottom_keyboard(),
        )
        return
    await message.answer_photo(
        BufferedInputFile(path.read_bytes(), filename="last_result.jpg"),
        caption="🖼 Последний результат 💛",
        reply_markup=format_keyboard() if JOBS.get(user_id) and JOBS[user_id].result else None,
    )


@router.callback_query(F.data.startswith("menu:"))
async def on_menu(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_allowed_id(callback.from_user.id):
        await callback.answer()
        return
    action = callback.data.split(":", 1)[1]
    await callback.answer()
    if action == "main":
        await send_main_menu(callback.message)
    elif action == "new":
        await state.clear()
        await callback.message.answer(
            "📸 Пришлите фото торта - лучше файлом, без сжатия ✨\n"
            "Дальше бот предложит случайную сцену, идеи или ваш вариант 🎲💡💬",
            reply_markup=bottom_keyboard(),
        )
    elif action == "guide":
        await show_guide(callback.message)
    elif action == "settings":
        await show_settings(callback.message, callback.from_user.id)
    elif action == "last":
        await send_last(callback.message, callback.from_user.id)


@router.callback_query(F.data.startswith("guide:"))
async def on_guide(callback: CallbackQuery) -> None:
    if not is_allowed_id(callback.from_user.id):
        await callback.answer()
        return
    section = callback.data.split(":", 1)[1]
    await callback.answer()
    await show_guide(callback.message, section)


@router.callback_query(F.data.startswith("set:"))
async def on_setting(callback: CallbackQuery) -> None:
    if not is_allowed_id(callback.from_user.id):
        await callback.answer()
        return
    key = callback.data.split(":", 1)[1]
    cycle_setting(callback.from_user.id, key)
    await callback.answer("Сохранено 💛")
    try:
        await callback.message.edit_text(
            settings_text(callback.from_user.id),
            reply_markup=settings_keyboard(callback.from_user.id),
        )
    except Exception:
        await show_settings(callback.message, callback.from_user.id)


# ---------- Нижняя панель навигации (reply-кнопки) ----------


@router.message(lambda message: message.text in REPLY_BUTTONS)
async def on_reply_button(message: Message, state: FSMContext) -> None:
    if not allowed(message):
        return
    await state.clear()
    text = message.text
    uid = message.from_user.id
    if text == BTN_MENU:
        await send_main_menu(message)
    elif text == BTN_BACK:
        job = JOBS.get(uid)
        if job is not None and job.source_jpeg is not None:
            await message.answer("🎨 Что делаем дальше?", reply_markup=choice_keyboard())
        else:
            await send_main_menu(message)
    elif text == BTN_NEW_PHOTO:
        await message.answer(
            "📸 Пришлите фото торта - лучше файлом, без сжатия ✨",
            reply_markup=bottom_keyboard(),
        )
    elif text in (BTN_GUIDE, BTN_HELP):
        await show_guide(message)
    elif text == BTN_SETTINGS:
        await show_settings(message, uid)
    elif text == BTN_LAST:
        await send_last(message, uid)


# ---------- Прием фото ----------


def _source_jpeg(image: Image.Image) -> bytes:
    buf = io.BytesIO()
    image.convert("RGB").save(buf, format="JPEG", quality=92)
    return buf.getvalue()


async def accept_photo(user_id: int, image: Image.Image, message: Message) -> None:
    save_debug("last_bot_source.jpg", image)
    JOBS[user_id] = Job(source_jpeg=_source_jpeg(image))
    await message.answer(
        "Фото получила! 💌\n"
        "Что делаем? 🎲 случайная сцена, 💡 идеи от меня или 💬 ваш фон словами",
        reply_markup=choice_keyboard(),
    )


async def accept_second_for_collage(
    user_id: int, image: Image.Image, message: Message, state: FSMContext
) -> None:
    await state.clear()
    job = JOBS.get(user_id)
    if job is None or job.result is None:
        await message.answer("🎨 Сначала сделайте основную картинку, потом второе фото 🖼")
        return
    collage = await asyncio.to_thread(compose_collage, job.result, image)
    job.result = collage
    save_debug("last_bot_result.jpg", collage)
    save_history(user_id, collage)
    buf = io.BytesIO()
    collage.save(buf, format="JPEG", quality=92)
    await message.answer_photo(
        BufferedInputFile(buf.getvalue(), filename="collage.jpg"),
        caption="Коллаж готов! 🎉 Изделие и второе фото рядом 🖼✨",
        reply_markup=format_keyboard(),
    )


@router.message(F.photo)
async def on_photo(message: Message, bot: Bot, state: FSMContext) -> None:
    if not allowed(message):
        return
    file = await bot.get_file(message.photo[-1].file_id)
    buf = await bot.download_file(file.file_path)
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(buf.read())))
    if await state.get_state() == Flow.waiting_collage_second.state:
        await accept_second_for_collage(message.from_user.id, image, message, state)
        return
    await accept_photo(message.from_user.id, image, message)


@router.message(F.document)
async def on_document(message: Message, bot: Bot, state: FSMContext) -> None:
    if not allowed(message):
        return
    mime = (message.document.mime_type or "").lower()
    if not mime.startswith("image/"):
        await message.answer("🖼 Нужен файл картинки - фото торта в исходном качестве 📸")
        return
    file = await bot.get_file(message.document.file_id)
    buf = await bot.download_file(file.file_path)
    image = ImageOps.exif_transpose(Image.open(io.BytesIO(buf.read())))
    if await state.get_state() == Flow.waiting_collage_second.state:
        await accept_second_for_collage(message.from_user.id, image, message, state)
        return
    await accept_photo(message.from_user.id, image, message)


# ---------- Сцены: случайная, идеи, свой фон ----------


@router.callback_query(F.data.startswith("scene:"))
async def on_scene(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_allowed_id(callback.from_user.id):
        await callback.answer()
        return
    job = JOBS.get(callback.from_user.id)
    if job is None or job.source_jpeg is None:
        await callback.answer("📸 Сначала пришлите фото торта 💌", show_alert=True)
        return
    parts = callback.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    await callback.answer()

    if action == "back":
        await callback.message.answer(
            "🎨 Что делаем дальше?",
            reply_markup=choice_keyboard(),
        )
        return
    if action == "random":
        _sid, label, prompt = pick_random_scene(job)
        job.last_scene_id = _sid
        await callback.message.answer(f"🎲 Выбрала сцену: {label}")
        await render(callback.from_user.id, prompt, callback.message, strict=True)
        return
    if action == "ideas":
        pool = [s for s in SCENES if s[0] != job.last_scene_id] or SCENES
        chosen = _RNG.sample(pool, k=min(3, len(pool)))
        job.proposal_ids = [s[0] for s in chosen]
        await callback.message.answer(
            "💡 Вот идеи, которые красиво лягут на это фото ✨\nНажмите понравившуюся:",
            reply_markup=ideas_keyboard(job.proposal_ids),
        )
        return
    if action == "pick" and len(parts) > 2 and parts[2] in SCENE_BY_ID:
        label, prompt = SCENE_BY_ID[parts[2]]
        job.last_scene_id = parts[2]
        await callback.message.answer(f"Выбрали: {label} ✨")
        await render(callback.from_user.id, prompt, callback.message, strict=True)
        return
    if action == "custom":
        await state.set_state(Flow.waiting_custom_prompt)
        await callback.message.answer(
            "💬 Опишите фон своими словами 🎨\n"
            "Например: деревянный стол, окно слева, утренний свет, рядом ничего лишнего ☀️\n"
            "Торт, гирлянды и надпись не трону - обещаю 🛡️"
        )
        return
    if action == "enhance":
        await render(
            callback.from_user.id, ENHANCE_SCENE, callback.message, strict=True
        )
        return


@router.message(Flow.waiting_custom_prompt)
async def on_custom_prompt(message: Message, state: FSMContext) -> None:
    if not allowed(message):
        return
    await state.clear()
    await render(message.from_user.id, message.text or "", message, strict=True)


# ---------- Инструменты после результата ----------


@router.callback_query(F.data.startswith("fmt:"))
async def on_format(callback: CallbackQuery, state: FSMContext) -> None:
    if not is_allowed_id(callback.from_user.id):
        await callback.answer()
        return
    job = JOBS.get(callback.from_user.id)
    if job is None or job.result is None:
        await callback.answer("🎨 Сначала сделайте картинку 💌", show_alert=True)
        return
    action = callback.data.split(":", 1)[1]
    uid = callback.from_user.id

    if action == "back":
        await callback.answer()
        await callback.message.answer(
            "🎨 Что делаем дальше?",
            reply_markup=choice_keyboard(),
        )
        return
    if action == "again":
        await callback.answer()
        if job.last_prompt:
            await render(uid, job.last_prompt, callback.message, strict=job.last_strict)
        return
    if action == "caption":
        await state.set_state(Flow.waiting_caption_details)
        await callback.message.answer(
            "🎂 Напишите одной строкой: какой торт, начинка, вес и цена - что есть ✍️\n"
            "Например: торт Сникерс, 2 кг, карамель и арахис, 4500 рублей 💛"
        )
        await callback.answer()
        return
    if action == "overlay":
        await state.set_state(Flow.waiting_overlay_text)
        await callback.message.answer(
            "✍️ Напишите текст для сторис - можно в две строки:\n"
            "Торт Сникерс на заказ 🎂\n"
            "2 кг - 4500 руб, свободна пятница 💌"
        )
        await callback.answer()
        return
    if action == "collage":
        await state.set_state(Flow.waiting_collage_second)
        await callback.message.answer(
            "🖼 Пришлите второе фото - например разрез торта 🎂\n"
            "Поставлю рядом с основным в красивый коллаж ✨"
        )
        await callback.answer()
        return
    if action == "file":
        buf = io.BytesIO()
        job.result.save(buf, format="JPEG", quality=95)
        await callback.message.answer_document(
            BufferedInputFile(buf.getvalue(), filename="cake.jpg")
        )
        await callback.answer()
        return

    ratio_w, ratio_h = FORMATS[action]
    framed = await asyncio.to_thread(crop_focus, job.result, ratio_w, ratio_h)
    buf = io.BytesIO()
    framed.save(buf, format="JPEG", quality=92)
    names = {"post_4x5": "📌 Пост 4:5", "square_1x1": "⬜ Квадрат 1:1", "story_9x16": "🤳 Сторис 9:16"}
    await callback.message.answer_photo(
        BufferedInputFile(buf.getvalue(), filename=f"cake_{action}.jpg"),
        caption=names.get(action, action),
        reply_markup=format_keyboard(),
    )
    await callback.answer()


@router.message(Flow.waiting_overlay_text)
async def on_overlay_text(message: Message, state: FSMContext) -> None:
    if not allowed(message):
        return
    await state.clear()
    job = JOBS.get(message.from_user.id)
    if job is None or job.result is None:
        await message.answer("🎨 Сначала сделайте картинку - кнопка «Обработать фото» 📸")
        return
    story = crop_focus(job.result, 9, 16)
    signed = await asyncio.to_thread(add_text_overlay, story, message.text or "")
    buf = io.BytesIO()
    signed.save(buf, format="JPEG", quality=92)
    await message.answer_photo(
        BufferedInputFile(buf.getvalue(), filename="story_signed.jpg"),
        caption="Сторис с подписью готова! 🎉 Текст кладет сам бот - красиво и без ошибок ✍️✨",
        reply_markup=format_keyboard(),
    )


@router.message(Flow.waiting_caption_details)
async def on_caption_details(message: Message, state: FSMContext) -> None:
    if not allowed(message):
        return
    await state.clear()
    await message.answer("✍️ Собираю текст поста... пара секунд ⏳")
    caption = await asyncio.to_thread(make_caption, message.text or "")
    await message.answer(caption)


async def _start_health_server() -> None:
    """HTTP-эндпоинт для Render Web Service: без открытого PORT сервис не поднимется."""
    from aiohttp import web

    async def health(_request: web.Request) -> web.Response:
        return web.Response(text="Milya bot is alive")

    app = web.Application()
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.getenv("PORT", "10000"))
    await web.TCPSite(runner, "0.0.0.0", port).start()
    log.info("health server listening on port %s", port)


async def main() -> None:
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN is empty. Fill cake-photo-bot/.env first.")
    if not ALLOWED:
        raise SystemExit("ALLOWED_USER_IDS is empty. Add Telegram IDs to .env.")
    if os.getenv("PORT"):
        await _start_health_server()
    dp = Dispatcher()
    dp.include_router(router)
    bot = Bot(TOKEN)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
