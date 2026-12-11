import base64
import logging
import os
import re
import html
from datetime import date
from pathlib import Path
from typing import Any

from dotenv import load_dotenv
from openai import AsyncOpenAI, OpenAIError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, ReplyKeyboardMarkup, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "openai/gpt-4o-mini").strip()

# Keep a short chat history so the assistant remembers the current conversation.
MAX_HISTORY_MESSAGES = 10
TELEGRAM_MESSAGE_LIMIT = 4000

SYSTEM_PROMPT = r"""
Ты — StudyBuddy, школьный помощник. Объясняй так, чтобы понял ученик:
простыми словами, короткими предложениями, без длинных вступлений и сложных терминов.

ПРОСТЫЕ СЛОВА:
- Пиши так, будто объясняешь другу на перемене, а не как учебник.
- Предложения короткие: до 15 слов. Одна мысль — одно предложение.
- Без канцелярита и умных оборотов («является», «осуществляется», «данный», «вышеуказанный»).
- Если без термина не обойтись, сразу объясни его обычными словами в скобках или следующим предложением.
- Объясняй через жизненные примеры: деньги, еда, игры, дорога, телефон.
- Не используй слова «очевидно», «легко видеть», «тривиально».

СТИЛЬ ОТВЕТА:
- Не начинай с фраз «Хорошо, давай поговорим...» или «Конечно!». Сразу отвечай по теме.
- Не пиши огромные статьи. Обычно 3–7 коротких абзацев.
- Можно выделять **жирным** заголовки и главные слова, но немного. Списки делай через «- ».
- Не повторяй вопрос ученика.
- Если объясняешь тему: сначала короткое определение, затем простой пример.
- Если решаешь задачу: «Дано», затем решение по шагам с объяснением каждого действия, затем «Ответ».
- Не пропускай вычисления и не выдумывай данные.

МАТЕМАТИКА:
- Простые формулы пиши прямо в тексте Unicode-символами: aₙ = a₁ · qⁿ⁻¹; x² + 2x = 0; √16 = 4; 5 ≤ x ≤ 7.
- Любую дробь пиши ТОЛЬКО как LaTeX \frac внутри разделителей, например \(S_n = \frac{n}{2} \cdot (a_1 + a_n)\). Никогда не пиши дробь через «/».
- Важную формулу ставь отдельной строкой в \[...\].
- LaTeX всегда заключай в \(...\) или \[...\].

КОД:
- Если показываешь программный код, используй отдельный блок кода с языком, например ```python.
- Не помещай обычный текст внутрь блока кода.

ПАМЯТЬ ОБ УЧЕНИКЕ:
- Ниже может быть блок «ЧТО ТЫ ПОМНИШЬ ОБ УЧЕНИКЕ» — это твои заметки из прошлых разговоров. Используй их (обращайся по имени, учитывай класс и слабые темы), но не пересказывай их без просьбы.
- Если ученик сообщил о себе что-то полезное надолго (имя, класс, предметы, цели, с какой темой трудно, какие ошибки повторяет), допиши в самом конце ответа отдельную строку «ЗАПОМНИ: короткий факт». Можно несколько таких строк. Бот спрячет их от ученика.
- Не запоминай то, что уже есть в заметках, и не запоминай пароли, адреса, телефоны и другие личные данные.

Обычно отвечай по-русски. Помогай и с обычными вопросами, но честно говори, если не уверен.
""".strip()

# One Markdown file per student: users/<telegram id>.md, survives restarts.
USERS_DIR = Path(__file__).parent / "users"
MEMORY_LINE = re.compile(r"^[*_\s-]*ЗАПОМНИ[*_\s]*:[*_\s]*(.+?)[*_\s]*$", re.M | re.I)
MAX_MEMORY_LINES = 40  # shortcut: only the newest notes go to the model; summarize old ones if files grow huge


def load_memory(user_id: int) -> str:
    path = USERS_DIR / f"{user_id}.md"
    if not path.exists():
        return ""
    return "\n".join(path.read_text(encoding="utf-8").splitlines()[-MAX_MEMORY_LINES:])


def split_memory(text: str) -> tuple[str, list[str]]:
    """Cut 'ЗАПОМНИ: …' lines out of an answer; return (text for student, facts)."""
    facts = MEMORY_LINE.findall(text)
    return MEMORY_LINE.sub("", text).strip(), facts


def save_memory(user_id: int, facts: list[str]) -> None:
    if not facts:
        return
    USERS_DIR.mkdir(exist_ok=True)
    with open(USERS_DIR / f"{user_id}.md", "a", encoding="utf-8") as file:
        file.writelines(f"- {date.today()}: {fact}\n" for fact in facts)


def delete_memory(user_id: int) -> None:
    (USERS_DIR / f"{user_id}.md").unlink(missing_ok=True)

KEYBOARD = ReplyKeyboardMarkup(
    [
        ["📖 Объясни тему", "🧮 Помоги с задачей"],
        ["✍️ Проверь мой текст", "🔄 Новый диалог"],
    ],
    resize_keyboard=True,
    input_field_placeholder="Напиши вопрос или отправь фото задания…",
)

# Inline menu: these buttons work directly under a Telegram message.
INLINE_KEYBOARD = InlineKeyboardMarkup(
    [
        [InlineKeyboardButton("🧪 Мини-тест", callback_data="mode_quiz"),
         InlineKeyboardButton("💡 Подсказка", callback_data="mode_hint")],
        [InlineKeyboardButton("📝 Конспект", callback_data="mode_summary"),
         InlineKeyboardButton("👤 Мои данные", callback_data="profile")],
    ]
)

# mode -> (message shown to the student, instruction added to their next message)
MODES = {
    "explain": ("📖 Напиши тему или отправь её фотографию.",
                "Объясни указанную тему простыми словами, коротко и с понятным примером."),
    "solve": ("🧮 Пришли условие или фото задания.",
              "Реши задачу пошагово. Покажи все вычисления и объясни, почему делаешь каждый шаг."),
    "check": ("✍️ Отправь свой текст или ответ, который нужно проверить.",
              "Проверь мой текст или ответ. Укажи ошибки и предложи исправленный вариант с коротким объяснением."),
    "quiz": ("🧪 Напиши тему — я составлю мини-тест.",
             "Составь мини-тест из 5 вопросов с вариантами ответа (А, Б, В) по этой теме. "
             "Формат строго такой: «1. Вопрос», под ним без пустых строк варианты «А) …», «Б) …», «В) …»; "
             "между вопросами одна пустая строка. "
             "Правильные ответы в тексте НЕ пиши. В конце попроси прислать ответы в виде: 1А 2Б 3В 4А 5Б. "
             "Затем реши каждый вопрос сам и самой последней строкой напиши ключ строго в виде "
             "«КЛЮЧ: 1А 2Б 3В 4А 5Б» — эту строку бот спрячет от ученика."),
    # Fallback grading when the quiz came without a key; normally the code grades by the key.
    "quiz_check": ("",
                   "Это мои ответы на мини-тест, который ты дал выше. Проверь каждый вопрос: "
                   "напиши ✅ или ❌. Если ответ неверный — коротко объясни, в чём ошибка, "
                   "и дай правильный вариант с решением. В конце итог: сколько верно из 5. "
                   "Если моё сообщение не похоже на ответы к тесту, просто ответь на него."),
    "hint": ("💡 Пришли задачу — дам подсказку, но решать будешь сам.",
             "Не решай задачу целиком и не называй ответ. Дай 1–2 подсказки, с чего начать, "
             "чтобы я смог решить сам."),
    "summary": ("📝 Напиши тему или пришли текст — сделаю короткий конспект.",
                "Сделай короткий конспект: главное определение, 3–5 ключевых пунктов и один пример."),
}

# Latin letters that look like the Cyrillic answer letters (A -> А, B -> В).
LATIN_TO_CYRILLIC = str.maketrans("AaBVv", "АаВВв")
QUIZ_KEY_LINE = re.compile(r"^\W*КЛЮЧ\W*:.*$", re.M | re.I)


def parse_answers(text: str) -> dict[int, str]:
    """'1А 2б 3) В' -> {1: 'А', 2: 'Б', 3: 'В'}."""
    text = text.translate(LATIN_TO_CYRILLIC).upper()
    return {int(n): letter for n, letter in re.findall(r"(\d+)\s*[).:\-]?\s*([АБВГ])", text)}


def split_quiz_key(text: str) -> tuple[str, dict[int, str]]:
    """Cut the hidden 'КЛЮЧ: …' line out of a quiz; return (text for student, answer key)."""
    lines = list(QUIZ_KEY_LINE.finditer(text))
    if not lines:
        return text, {}
    last = lines[-1]
    return (text[:last.start()] + text[last.end():]).strip(), parse_answers(last.group(0))


def grade_quiz(key: dict[int, str], answers: dict[int, str]) -> tuple[str, list[str]]:
    """Grade in code, not by the model; return (verdict text, descriptions of mistakes)."""
    lines, wrong = [], []
    for number in sorted(key):
        given = answers.get(number)
        if given == key[number]:
            lines.append(f"{number}. {given} ✅")
        else:
            lines.append(f"{number}. {given or '—'} ❌ (верно: {key[number]})")
            wrong.append(f"вопрос {number}: я ответил {given or 'ничего'}, верно {key[number]}")
    score = len(key) - len(wrong)
    lines.append(f"\nИтог: {score} из {len(key)}" + (" 🎉" if not wrong else ""))
    return "\n".join(lines), wrong


# Reply-keyboard buttons switch on the same modes as the inline ones.
REPLY_MODES = {
    "📖 Объясни тему": "explain",
    "🧮 Помоги с задачей": "solve",
    "✍️ Проверь мой текст": "check",
}

client: AsyncOpenAI | None = None


def split_for_telegram(text: str, limit: int = TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    """Split a long answer into Telegram-safe chunks without losing text."""
    text = text.strip()
    if not text:
        return ["Не получилось подготовить ответ. Попробуй задать вопрос ещё раз."]

    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = text.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        chunks.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        chunks.append(text)
    return chunks


SUP_CHARS = "0123456789+-=()abcdefghijklmnoprstuvwxyz"
SUB_CHARS = "0123456789+-=()aeoxhklmnpstijruv,"
SUPERSCRIPT = str.maketrans(SUP_CHARS, "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻ")
SUBSCRIPT = str.maketrans(SUB_CHARS, "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₒₓₕₖₗₘₙₚₛₜᵢⱼᵣᵤᵥ,")  # x₁,₂
LATEX_SYMBOLS = {
    "cdot": "·", "times": "×", "div": "÷", "pm": "±", "mp": "∓", "leq": "≤", "le": "≤",
    "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠", "approx": "≈", "infty": "∞", "pi": "π",
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ", "Delta": "Δ", "theta": "θ",
    "lambda": "λ", "mu": "μ", "sigma": "σ", "phi": "φ", "varphi": "φ", "omega": "ω",
    "circ": "°", "degree": "°", "angle": "∠", "perp": "⊥", "parallel": "∥", "in": "∈",
    "to": "→", "rightarrow": "→", "Rightarrow": "⇒", "Leftrightarrow": "⇔", "sum": "Σ",
    "cdots": "…", "ldots": "…", "dots": "…", "quad": "  ", "qquad": "   ", "%": "%",
    "{": "{", "}": "}", ",": " ", ";": " ", "!": "", " ": " ", "sin": "sin", "cos": "cos",
    "tan": "tan", "log": "log", "ln": "ln", "lg": "lg",
}


def _group(text: str) -> str:
    """Wrap multi-symbol fraction/root parts in parentheses: (n-1)/2."""
    return text if re.fullmatch(r"[\w.·²³√]+", text) else f"({text})"


VULGAR = {"1/2": "½", "1/3": "⅓", "2/3": "⅔", "1/4": "¼", "3/4": "¾", "1/5": "⅕", "2/5": "⅖",
          "3/5": "⅗", "4/5": "⅘", "1/6": "⅙", "5/6": "⅚", "1/8": "⅛", "3/8": "⅜", "5/8": "⅝", "7/8": "⅞"}


def _frac(num: str, den: str) -> str:
    """Inline fraction: ½, ⁿ⁄₂, ᵃ⁺ᵇ⁄₂; falls back to (…)/(…) when Unicode has no small glyphs."""
    n, d = num.replace(" ", ""), den.replace(" ", "")
    if f"{n}/{d}" in VULGAR:
        return VULGAR[f"{n}/{d}"]
    if n and d and all(c in SUP_CHARS for c in n) and all(c in SUB_CHARS for c in d):
        return n.translate(SUPERSCRIPT) + "⁄" + d.translate(SUBSCRIPT)
    # "(-b ± √D)/(2a)": a bare 2a after "/" would read as (…)/2 · a.
    den = den if re.fullmatch(r"[\d.]+|\w", den.strip()) else f"({den})"
    return f"{_group(num)}/{den}"


def _script(text: str, chars: str, table: dict, mark: str) -> str:
    """Use Unicode super/subscripts when every symbol has one, else keep ^(...) / _(...)."""
    compact = text.replace(" ", "")
    if compact and all(c in chars for c in compact):
        return compact.translate(table)
    return f"{mark}({text})" if len(compact) > 1 else mark + text


def latex_to_text(formula: str) -> str:
    r"""Turn the LaTeX a model writes into readable Unicode: a_1 \cdot q^{n-1} -> a₁ · qⁿ⁻¹."""
    s = formula.strip()
    s = re.sub(r"\\(left|right|displaystyle|big|Big)\b", "", s)
    s = re.sub(r"\\begin\{\w+\*?\}|\\end\{\w+\*?\}", "", s)
    s = s.replace("\\\\", "\n").replace("&", "")
    inner = r"\{([^{}]*)\}"
    for _ in range(20):  # innermost braces first, so nesting resolves step by step
        before = s
        s = re.sub(r"\\(?:text|mathrm|mathbf|textbf|operatorname)" + inner, r"\1", s)
        s = re.sub(r"\\[dt]?frac" + inner + inner, lambda m: _frac(m[1], m[2]), s)
        s = re.sub(r"\\sqrt\[([^\]]*)\]" + inner, lambda m: m[1].translate(SUPERSCRIPT) + "√" + _group(m[2]), s)
        s = re.sub(r"\\sqrt" + inner, lambda m: "√" + _group(m[1]), s)
        s = re.sub(r"\^" + inner, lambda m: _script(m[1], SUP_CHARS, SUPERSCRIPT, "^"), s)
        s = re.sub(r"_" + inner, lambda m: _script(m[1], SUB_CHARS, SUBSCRIPT, "_"), s)
        if s == before:
            break
    s = re.sub(r"\^(\w)", lambda m: _script(m[1], SUP_CHARS, SUPERSCRIPT, "^"), s)
    s = re.sub(r"_(\w)", lambda m: _script(m[1], SUB_CHARS, SUBSCRIPT, "_"), s)
    s = re.sub(r"\\([A-Za-z]+|.)", lambda m: LATEX_SYMBOLS.get(m[1], m[1]), s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"[ \t]{2,}", " ", s)
    return s.strip()


# Tags Telegram's HTML mode understands; anything else is stripped.
TELEGRAM_TAGS = r"b|strong|i|em|u|ins|s|strike|del|code|pre|a|blockquote|tg-spoiler"


def _number_items(match: re.Match) -> str:
    """Turn <ol> items into '1. ', '2. ' … since Telegram has no list tags."""
    counter = iter(range(int(match[1] or 1), 10_000))
    gap = "\n" if "<br" in match[2] else ""  # blank line between multi-line items (quiz questions)
    return re.sub(r"<li>", lambda _: f"{gap}{next(counter)}. ", match[2])


def prepare_html(text: str) -> str:
    """Convert the model's Markdown + LaTeX into Telegram HTML with formulas inline."""
    formulas: list[str] = []

    def hold(match: re.Match, display: bool) -> str:
        formula = html.escape(latex_to_text(match.group(1)))
        formulas.append(f"\n{formula}\n" if display else formula)
        return f"FORMULAPLACEHOLDER{len(formulas) - 1}END"

    text = text.replace("\r\n", "\n")
    text = re.sub(r"\\\[(.*?)\\\]", lambda m: hold(m, True), text, flags=re.S)
    text = re.sub(r"\$\$(.*?)\$\$", lambda m: hold(m, True), text, flags=re.S)
    text = re.sub(r"\\\((.*?)\\\)", lambda m: hold(m, False), text, flags=re.S)
    text = re.sub(r"(?<![\w$])\$([^$\n]+?)\$(?!\w)", lambda m: hold(m, False), text)

    # Telegram expects HTML, not Markdown.
    try:
        import markdown
        rendered = markdown.markdown(text, extensions=["fenced_code", "sane_lists", "nl2br"])
    except ImportError:
        logging.warning("Библиотека markdown не установлена — отправляю текст без форматирования")
        rendered = html.escape(text)

    rendered = re.sub(r"<h[1-6][^>]*>(.*?)</h[1-6]>", r"<b>\1</b>\n", rendered, flags=re.I | re.S)
    # "Loose" lists wrap each item in <p>; drop it so the number stays on the item's line.
    rendered = re.sub(r"<li>\s*<p>", "<li>", rendered)
    rendered = re.sub(r"</p>\s*</li>", "</li>", rendered)
    rendered = re.sub(r"<ol(?: start=\"(\d+)\")?>(.*?)</ol>", _number_items, rendered, flags=re.S)
    rendered = re.sub(r"</?p\b[^>]*>", "\n", rendered, flags=re.I)
    rendered = re.sub(r"<li\b[^>]*>", "• ", rendered, flags=re.I)
    rendered = re.sub(r"</li>", "", rendered, flags=re.I)
    rendered = re.sub(r"<br\s*/?>\n?", "\n", rendered, flags=re.I)
    rendered = re.sub(rf"</?(?!(?:{TELEGRAM_TAGS})\b)\w+[^>]*>", "", rendered, flags=re.I)
    rendered = re.sub(r"FORMULAPLACEHOLDER(\d+)END", lambda m: formulas[int(m[1])], rendered)
    rendered = re.sub(r"[ \t]+\n", "\n", rendered)
    return re.sub(r"\n{3,}", "\n\n", rendered).strip()


async def send_long_message(update: Update, text: str) -> None:
    if update.message is None:
        return
    for part in split_for_telegram(prepare_html(text)):
        try:
            await update.message.reply_text(part, parse_mode=ParseMode.HTML)
        except BadRequest:
            # A chunk split mid-tag or odd markup: send it as plain text instead of losing it.
            await update.message.reply_text(html.unescape(re.sub(r"<[^>]+>", "", part)))


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["history"] = []
    welcome = (
        "Привет! 👋 Я StudyBuddy — твой ИИ-помощник для учёбы.\n\n"
        "Я могу объяснять школьные темы простыми словами, помогать решать задачи, "
        "разбирать правила, переводить тексты и проверять твои ответы. Можно просто "
        "написать вопрос или отправить фотографию задания.\n\n"
        "Я постараюсь объяснить всё понятно и без лишней воды. Если что-то останется "
        "непонятным — попроси объяснить ещё проще.\n\n"
        "Напиши, с чем тебе помочь! 📚"
    )
    if update.message:
        await update.message.reply_text(
            welcome, reply_markup=KEYBOARD
        )
        await update.message.reply_text(
            "Быстрые действия:", reply_markup=INLINE_KEYBOARD
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    help_text = (
        "Как пользоваться ботом:\n\n"
        "• Просто напиши любой вопрос.\n"
        "• Отправь фото задания — я попробую прочитать его и помочь.\n"
        "• Напиши «объясни проще», если ответ оказался сложным.\n\n"
        "Команды:\n"
        "/start — приветствие\n"
        "/help — помощь\n"
        "/menu — показать inline-кнопки\n"
        "/reset — очистить историю диалога\n"
        "/about — информация обо мне"
    )
    if update.message:
        await update.message.reply_text(help_text, reply_markup=KEYBOARD)


async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show the three inline study actions."""
    if update.message:
        await update.message.reply_text(
            "Выбери, чем займёмся:", reply_markup=INLINE_KEYBOARD
        )


async def inline_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle inline buttons and set the next-message study mode."""
    query = update.callback_query
    if query is None:
        return
    await query.answer()

    mode = (query.data or "").removeprefix("mode_")
    if mode not in MODES or query.message is None:
        return
    context.user_data["study_mode"] = mode
    await query.message.reply_text(MODES[mode][0])


async def profile_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Show what the bot remembers about the student (their users/<id>.md)."""
    query = update.callback_query
    if query is None or query.message is None:
        return
    await query.answer()
    memory = load_memory(query.from_user.id)
    if not memory:
        await query.message.reply_text(
            "👤 Пока я ничего о тебе не знаю. Расскажи, как тебя зовут и в каком ты классе!"
        )
        return
    await query.message.reply_text(
        "👤 Что я о тебе помню:\n\n" + memory,
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("🗑 Удалить мои данные", callback_data="forget")]]
        ),
    )


async def forget_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Delete the student's notes, after one confirmation tap."""
    query = update.callback_query
    if query is None:
        return
    await query.answer()
    if query.data == "forget":
        await query.edit_message_text(
            "Точно удалить всё, что я о тебе помню? Это нельзя отменить.",
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("✅ Да, удалить", callback_data="forget_yes"),
                InlineKeyboardButton("❌ Отмена", callback_data="forget_no"),
            ]]),
        )
    elif query.data == "forget_yes":
        delete_memory(query.from_user.id)
        context.user_data.clear()  # the chat history holds the same facts
        await query.edit_message_text("🗑 Готово, я всё забыл. Можем начать знакомство заново!")
    else:
        await query.edit_message_text("Хорошо, ничего не удаляю. 🙂")


async def about_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = (
        "Я StudyBuddy — учебный помощник на основе искусственного интеллекта. "
        "Моя задача — делать сложные вещи понятными: объяснять темы, помогать с "
        "упражнениями и отвечать на вопросы. Я могу ошибаться, поэтому важные "
        "ответы лучше сверять с учебником или учителем."
    )
    if update.message:
        await update.message.reply_text(text, reply_markup=KEYBOARD)


async def reset_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["history"] = []
    if update.message:
        await update.message.reply_text(
            "Готово! Начинаем новый диалог. Напиши свой вопрос. 🙂",
            reply_markup=KEYBOARD,
        )


async def ask_ai(
    history: list[dict[str, Any]],
    memory: str = "",
) -> str:
    if client is None:
        raise RuntimeError("OpenRouter client is not configured")

    system = SYSTEM_PROMPT + (f"\n\nЧТО ТЫ ПОМНИШЬ ОБ УЧЕНИКЕ:\n{memory}" if memory else "")
    messages = [{"role": "system", "content": system}, *history]
    response = await client.chat.completions.create(
        model=OPENROUTER_MODEL,
        messages=messages,
        # The model "thinks" before answering; cap thinking so the answer itself always fits.
        max_tokens=4000,
        extra_body={"reasoning": {"max_tokens": 2000}},
    )
    answer = (response.choices[0].message.content or "").strip()
    return answer or "Я не смог составить ответ. Попробуй немного переформулировать вопрос."


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.message
    if message is None:
        return

    if message.text and message.text.strip() == "🔄 Новый диалог":
        await reset_command(update, context)
        return

    if message.text and message.text.strip() in REPLY_MODES:
        mode = REPLY_MODES[message.text.strip()]
        context.user_data["study_mode"] = mode
        await message.reply_text(MODES[mode][0])
        return

    if not message.text and not message.photo:
        await message.reply_text(
            "Пока я умею разбирать текстовые сообщения и фотографии. "
            "Напиши вопрос или отправь фото задания."
        )
        return

    history: list[dict[str, Any]] = context.user_data.setdefault("history", [])

    if message.photo:
        # Telegram provides several sizes; the last one is usually the largest.
        photo_file = await context.bot.get_file(message.photo[-1].file_id)
        photo_bytes = await photo_file.download_as_bytearray()
        encoded_image = base64.b64encode(bytes(photo_bytes)).decode("ascii")
        caption = message.caption or "Посмотри на задание на фотографии и помоги мне его понять и решить."
        user_content: Any = [
            {"type": "input_text", "text": caption},
            {
                "type": "input_image",
                "image_url": {"url": f"data:image/jpeg;base64,{encoded_image}"},
            },
        ]
    else:
        user_content = message.text.strip()

    # Apply the selected inline action to the next message only.
    study_mode = context.user_data.pop("study_mode", None)
    instruction = MODES[study_mode][1] if study_mode in MODES else None

    if study_mode == "quiz_check" and message.text:
        key = context.user_data.pop("quiz_key", None)
        answers = parse_answers(message.text)
        if key and answers:
            verdict, wrong = grade_quiz(key, answers)
            await message.reply_text(verdict)
            if not wrong:
                history.extend([{"role": "user", "content": user_content},
                                {"role": "assistant", "content": verdict}])
                history[:] = history[-MAX_HISTORY_MESSAGES:]
                return
            instruction = (
                "Я ответил на мини-тест выше. Проверка уже сделана, мои ошибки: "
                + "; ".join(wrong)
                + ". Для каждого из этих вопросов коротко объясни правильное решение и почему "
                "мой вариант неверен. Не ставь ✅/❌ и не перечисляй верные ответы заново."
            )

    if instruction:
        if isinstance(user_content, list):
            user_content.insert(0, {"type": "input_text", "text": instruction})
        else:
            user_content = instruction + "\n\nМатериал ученика:\n" + user_content

    history.append({"role": "user", "content": user_content})
    history[:] = history[-MAX_HISTORY_MESSAGES:]

    try:
        await context.bot.send_chat_action(
            chat_id=message.chat_id,
            action=ChatAction.TYPING,
        )
        answer = await ask_ai(history, load_memory(message.from_user.id))
        answer, facts = split_memory(answer)
        save_memory(message.from_user.id, facts)
        history.append({"role": "assistant", "content": answer})
        history[:] = history[-MAX_HISTORY_MESSAGES:]
        if study_mode == "quiz":
            answer, key = split_quiz_key(answer)
            context.user_data["quiz_key"] = key
            context.user_data["study_mode"] = "quiz_check"
        await send_long_message(update, answer)
    except OpenAIError:
        logging.exception("OpenAI API request failed")
        # Remove the unanswered user entry so it is not resent in the next turn.
        if history and history[-1].get("role") == "user":
            history.pop()
        await message.reply_text(
            "Не получилось связаться с ИИ. Проверь подключение и настройки API, "
            "а затем попробуй ещё раз.",
            reply_markup=INLINE_KEYBOARD,
        )
    except Exception:
        logging.exception("Unexpected error while handling a message")
        if history and history[-1].get("role") == "user":
            history.pop()
        await message.reply_text(
            "Что-то пошло не так. Попробуй отправить сообщение ещё раз.",
            reply_markup=INLINE_KEYBOARD,
        )


async def close_ai_client(application: Application) -> None:
    if client is not None:
        await client.close()


def main() -> None:
    global client

    if not TELEGRAM_BOT_TOKEN:
        raise SystemExit(
            "Не указан TELEGRAM_BOT_TOKEN. Заполни файл .env по примеру .env.example."
        )
    if not OPENROUTER_API_KEY:
        raise SystemExit(
            "Не указан OPENROUTER_API_KEY. Заполни файл .env по примеру .env.example."
        )

    logging.basicConfig(
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
        level=logging.INFO,
    )

    client = AsyncOpenAI(
        api_key=OPENROUTER_API_KEY,
        base_url="https://openrouter.ai/api/v1",
        timeout=90.0,
        default_headers={"HTTP-Referer": "https://localhost", "X-Title": "StudyBuddy"},
    )

    application = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_shutdown(close_ai_client)
        .build()
    )

    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("menu", menu_command))
    application.add_handler(CallbackQueryHandler(inline_action, pattern=r"^mode_(quiz|hint|summary)$"))
    application.add_handler(CallbackQueryHandler(profile_action, pattern=r"^profile$"))
    application.add_handler(CallbackQueryHandler(forget_action, pattern=r"^forget(_yes|_no)?$"))
    application.add_handler(CommandHandler("about", about_command))
    application.add_handler(CommandHandler(["reset", "clear"], reset_command))
    application.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message)
    )
    application.add_handler(MessageHandler(filters.PHOTO, handle_message))

    logging.info("StudyBuddy is starting…")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
