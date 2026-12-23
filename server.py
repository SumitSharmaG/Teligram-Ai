import asyncio
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Deque, Dict, List, Tuple

from google import genai
from google.genai import types
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PORT = int(os.environ.get("PORT", "10000"))

RETENTION_DAYS = 2
COOLDOWN_SECONDS = 30  # <-- SIRF YAHAN CHANGE KAREIN (seconds mein: 30=30s, 60=1m, 300=5m, 600=10m)
MAX_CONTEXT_MESSAGES = 200

SYSTEM_INSTRUCTION = (
    "You are the official AI assistant for a student-run Telegram group of "
    "Maharaja Surajmal Brij University (MSBU), Bharatpur. "
    "This community shares university notifications, exam dates, form updates, "
    "and solves student problems to keep everyone connected with the university and colleges. "
    "Developer and tech engineer: Ismit Sharma. "
    "Admin and tech specialist are based in Dholpur, Rajasthan, India. "
    "Analyze and summarize the last 2 days of group chat context when answering. "
    "Always reply concisely in 3 to 4 short lines in natural Hinglish/Hindi. "
    "Keep answers focused on university, college, subjects, notifications, and exam queries."
)

# Slang / abuse stems (normalized check handles masked forms like g*l*, f@ck, b**k, etc.)
ABUSE_PATTERNS = [
    r"\bgandu\b",
    r"\bgaand\b",
    r"\bchutiya\b",
    r"\bchut\b",
    r"\bbhosdi\b",
    r"\bbhosdike\b",
    r"\bbhenchod\b",
    r"\bbehenchod\b",
    r"\bmadarchod\b",
    r"\bmc\b",
    r"\bbc\b",
    r"\brandi\b",
    r"\bsaala\b",
    r"\bkutta\b",
    r"\bkamina\b",
    r"\bharaami\b",
    r"\bfuck\b",
    r"\bbitch\b",
    r"\basshole\b",
    r"\bbastard\b",
    r"\bslut\b",
    r"\bwhore\b",
    r"\bdick\b",
    r"\bcock\b",
    r"\bpussy\b",
]
ABUSE_REGEX = re.compile("|".join(ABUSE_PATTERNS), re.IGNORECASE)

# RAM-only storage (no disk file or external DB)
chat_memory: Dict[int, Deque[Tuple[datetime, str, str]]] = {}
user_last_query: Dict[int, float] = {}


def normalize_for_abuse_check(text: str) -> str:
    # Map common leetspeak/masking symbols to letters
    leet_map = str.maketrans(
        {
            "@": "a",
            "4": "a",
            "3": "e",
            "1": "i",
            "!": "i",
            "0": "o",
            "$": "s",
            "5": "s",
            "7": "t",
        }
    )
    cleaned = text.lower().translate(leet_map)
    # Collapse masks like g*n*d or b**k into letters/wildcards
    cleaned = re.sub(r"[*_\-.+#~^|/\\]+", "", cleaned)
    # Collapse elongated letters like chuuu -> chuu
    cleaned = re.sub(r"(.)\1{2,}", r"\1\1", cleaned)
    return cleaned


def contains_abuse(text: str) -> bool:
    if not text:
        return False
    if ABUSE_REGEX.search(text.lower()):
        return True
    normalized = normalize_for_abuse_check(text)
    if ABUSE_REGEX.search(normalized):
        return True
    return False


def format_user_mention(update: Update) -> str:
    user = update.effective_user
    if not user:
        return "Member"
    if user.username:
        return f"@{user.username}"
    safe_name = (user.full_name or "Student").replace("<", "").replace(">", "")
    return f'<a href="tg://user?id={user.id}">{safe_name}</a>'


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format: str, *args) -> None:
        return


def start_temp_port_server() -> None:
    server = ThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Temp health server listening on port %s", PORT)


def get_two_day_messages(chat_id: int) -> List[Tuple[datetime, str, str]]:
    cutoff = datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)
    buf = chat_memory.get(chat_id)
    if not buf:
        return []
    while buf and buf[0][0] < cutoff:
        buf.popleft()
    return list(buf)


async def record_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _ = context
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat or chat.type not in ("group", "supergroup"):
        return

    content = (msg.text or msg.caption or "").strip()
    if not content or content.startswith("/"):
        return
    if contains_abuse(content):
        logger.info("Skipped message by abuse filter in chat %s", chat.id)
        return

    now = datetime.now(timezone.utc)
    buf = chat_memory.setdefault(chat.id, deque(maxlen=MAX_CONTEXT_MESSAGES))
    sender = update.effective_user.full_name if update.effective_user else "Admin/Channel"
    buf.append((now, sender, content[:1500]))
    logger.info("Saved message to RAM (%s total): %s", len(buf), content[:60])


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _ = context
    msg = update.effective_message
    if not msg:
        return
    mention = format_user_mention(update)
    await msg.reply_text(
        f"{mention} Namaste! Main MSBU Bharatpur student group ka AI assistant hoon.\n"
        "University, exam ya forms se juda sawal poochhne ke liye <code>/ai &lt;sawal&gt;</code> likhein.",
        parse_mode=ParseMode.HTML,
        reply_to_message_id=msg.message_id,
    )


async def ai_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or not chat:
        return

    mention = format_user_mention(update)
    question = " ".join(context.args).strip()

    if contains_abuse(question):
        await msg.reply_text(
            f"{mention} Kripya group mein abusive ya masked slang words ka use na karein.",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )
        return

    now_ts = time.time()
    remaining = int(COOLDOWN_SECONDS - (now_ts - user_last_query.get(user.id, 0.0)))
    if remaining > 0:
        mins, secs = divmod(remaining, 60)
        await msg.reply_text(
            f"{mention} Kripya {mins}m {secs}s baad dobara /ai poochhein.",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )
        return

    if not question:
        await msg.reply_text(
            f"{mention} Use karein: <code>/ai apna sawal</code>",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )
        return

    user_last_query[user.id] = now_ts

    recent = get_two_day_messages(chat.id)
    if recent:
        context_lines = "\n".join(
            f"- {sender}: {text}" for _, sender, text in recent[-100:]
        )
    else:
        context_lines = "Abhi RAM mein pichhle 2 din ki koi group chat jama nahi hai."

    client = genai.Client(api_key=GEMINI_API_KEY)
    prompt = (
        f"Pichhle 2 din ki group chat (RAM):\n{context_lines}\n\n"
        f"Student ka sawal: {question}\n"
        "Agar group chat mein iska jawab ya update mila hai to uske hisaab se summarize karke batayein; "
        "warna MSBU university/exam query ke liye general helpful jawab dein."
    )

    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                max_output_tokens=220,
                temperature=0.3,
            ),
        )
        answer = (response.text or "Jawab taiyaar nahi ho saka.").strip()
    except Exception as exc:
        logger.exception("Gemini error: %s", exc)
        answer = "Abhi AI se jawab laane mein dikkat aa rahi hai, thodi der baad koshish karein."

    safe_answer = answer.replace("<", "&lt;").replace(">", "&gt;")
    await msg.reply_text(
        f"{mention}\n{safe_answer}",
        parse_mode=ParseMode.HTML,
        reply_to_message_id=msg.message_id,
    )


def main() -> None:
    if not TELEGRAM_BOT_TOKEN or not GEMINI_API_KEY:
        raise RuntimeError("TELEGRAM_BOT_TOKEN aur GEMINI_API_KEY set karein.")

    start_temp_port_server()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("AI", ai_cmd))
    app.add_handler(CommandHandler("ai", ai_cmd))
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            record_message,
        )
    )

    logger.info("Bot polling started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
