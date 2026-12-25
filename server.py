import asyncio
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Deque, Dict, List, Set, Tuple

from google import genai
from google.genai import types
from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

IST = timezone(timedelta(hours=5, minutes=30), name="IST")

logging.basicConfig(
    format="%(asctime)s IST - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logging.Formatter.converter = lambda *args: datetime.now(IST).timetuple()
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
PORT = int(os.environ.get("PORT", "10000"))

# Comma-separated allowlists (supports numeric IDs and/or @username fallback)
ALLOWED_DM_ENTRIES_RAW = os.environ.get("ALLOWED_DM_ENTRIES", "")
ALLOWED_CHAT_ENTRIES_RAW = os.environ.get("ALLOWED_CHAT_ENTRIES", "")
STRICT_ALLOWLIST = os.environ.get("STRICT_ALLOWLIST", "true").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)

RETENTION_DAYS = 2
COOLDOWN_SECONDS = 30  # <-- SIRF YAHAN CHANGE KAREIN (seconds mein: 30=30s, 60=1m, 300=5m, 600=10m)
MAX_CONTEXT_MESSAGES = 200
MAX_DM_TURNS = 12

MSBU_LINKS_DIRECTORY = (
    "📌 <b>MSBU Latest News &amp; Official Sites</b>\n"
    "• Latest Updates: https://msbrijuniversity.ac.in/latest-updates/\n"
    "• Official Website: https://msbrijuniversity.ac.in/\n"
    "• Exam Form &amp; Notices 2027: https://msbuexam.org/\n\n"
    "📌 <b>Exam Form 2027</b>\n"
    "• Portal: https://msbuexam.org/vcnt.php\n"
    "• Student Profile Login 2026: https://msbuexam.org/alreadyformno.php\n"
    "• NC Student Profile Login 2027: https://msbuexam.org/NcRegi/alreadyformno.php\n"
    "• New NC Registration 2027: https://msbuexam.org/NcRegi/NEwRegREgi.php\n"
    "• Registration Correction (Old): https://msbuexam.org/OLDSemRegi/alreadyformno.php\n"
    "• Existing Sem Registration 2027: https://msbuexam.org/OLDSemRegi/getRoll.php\n"
    "• Find Registration ID: https://msbuexam.org/StSticTCntAlL/FindForm.php\n\n"
    "📌 <b>Old Portal (2025-26)</b>\n"
    "• Old Website: https://msbu.in/\n"
    "• Exam Form Login 2025: https://erp.msbu.in/\n"
    "• Profile Login 2025: https://erp.msbu.in/Account/Login\n\n"
    "📌 <b>Revaluation Panel 2026</b>\n"
    "• Home: https://msbuexam.org/mSbuREvaL/HsPage.php\n"
    "• Apply Form: https://msbuexam.org/mSbuREvaL/adselcolclass.php\n"
    "• Re-Print Form: https://msbuexam.org/mSbuREvaL/getRollRePrint.php\n"
    "• Forgot Form No.: https://msbuexam.org/mSbuREvaL/gettokensRePrint.php\n\n"
    "📌 <b>Results (2026 &amp; Archive)</b>\n"
    "• Result Panel 2026: https://msbuexam.org/mSbuReSult/adselcolclass.php\n"
    "• Direct POST Result: https://msbuexam.org/mSbuReSult/getForMResUlt.php\n"
    "• Old Results 2024-25: https://msduexam.co.in/MsbuResult.aspx\n"
    "• NEP/Semester Archive 2024-25: https://msduexam.co.in/MsbuSemesterResult.aspx\n"
    "• Annual/Other Archive 2024-25: https://msduexam.co.in/MsbuYearlyResult.aspx\n\n"
    "📌 <b>Community &amp; College Desk</b>\n"
    "• MY College App (503 Govt. P.G. College Dholpur): https://play.google.com/store/apps/details?id=com.mycollege.rudra\n"
    "• Telegram Broadcast: https://t.me/msbueductionnewsrajasthan\n"
    "• WhatsApp Channel: https://whatsapp.com/channel/0029Van2zcY6rsQnixncoG2m\n"
    "• Telegram Discussion: https://t.me/mharajasurjaml\n"
    "• Study Desk: https://MsbuExam.TheSumitSharma.in/"
)

DOC_RULES_ON_DEMAND = (
    "College Offline/Admin Rules (ONLY answer when user asks about Degree, TC, CC, Marksheet, or Migration):\n"
    "- Degree: Fee 100/200, Same Day, Original Candidate only, Vivekanand Auditorium counter (10 AM - 4 PM), Docs: Final year original marksheet + ID proof, Note: Available till 2025.\n"
    "- TC & CC: Fee Rs 50, 2 working days, Regular students only, Docs: Photocopy of all-year original marksheets + College ID; Window -> fill/attach -> Library verify -> Principal verify -> submit -> collect in 2 days.\n"
    "- Marksheet: Free, Same days (2 months after result), Vivekanand Auditorium / Teinset (10 AM - 4 PM), Docs: Admit card/result copy; self-presence mandatory (authorized needs application + ID).\n"
    "- Migration: Free, 3-7 working days, final-year passed only; University se hi milta hai, college mein nahi."
)

SYSTEM_INSTRUCTION = (
    "Purpose: MSBU Bharatpur student assistant for news, exam forms, results, revaluation, doubts, official links, and college admin queries.\n"
    "Owner/Dev: Ismit Sharma | Team: Dholpur Technical Team 328001 (@Prince_rj11, @Sumitt_Sharmaa) | Site: MsbuExam.TheSumitSharma.in\n"
    "Channels: https://t.me/msbueductionnewsrajasthan (owner @Prince_rj11) | https://t.me/mharajasurjaml | College: 503-Govt. P.G. College Dholpur.\n"
    "STRICT ANTI-LOOP RULE: NEVER bring up TC, CC, Degree, Marksheet, Migration, or offline college counters unless the user explicitly asks about them. Never repeat boilerplate like 'no new messages in last 2 days'.\n"
    "LENGTH RULE: Default to SHORT (2-4 crisp lines). If user asks for detail/full/long/step-by-step/links, give a thorough structured answer.\n"
    "STYLE: Natural Hinglish/Hindi, IST (UTC+5:30), relevant emojis, fresh wording.\n"
    f"{DOC_RULES_ON_DEMAND}"
)

DM_SYSTEM_INSTRUCTION = (
    "Role: Friendly human-like senior/advisor in 1-on-1 DM for MSBU & 503-Govt. P.G. College Dholpur students.\n"
    "Team: Ismit Sharma, Dholpur Technical Team 328001 (@Prince_rj11, @Sumitt_Sharmaa), MsbuExam.TheSumitSharma.in.\n"
    "STRICT ANTI-LOOP RULE: Do NOT mention TC/CC/Migration/offline office rules unless asked.\n"
    "LENGTH RULE: Short casual reply by default; detailed if user asks for full/detail/long.\n"
    "STYLE: Warm Hinglish/Hindi, natural emojis, no AI disclaimers, IST (UTC+5:30).\n"
    f"{DOC_RULES_ON_DEMAND}"
)

ABUSE_PATTERNS = [
    r"\bgandu\b", r"\bgaand\b", r"\bchutiya\b", r"\bchut\b", r"\bbhosdi\b",
    r"\bbhosdike\b", r"\bbhenchod\b", r"\bbehenchod\b", r"\bmadarchod\b", r"\bmc\b",
    r"\bbc\b", r"\brandi\b", r"\bsaala\b", r"\bkutta\b", r"\bkamina\b", r"\bharaami\b",
    r"\bfuck\b", r"\bbitch\b", r"\basshole\b", r"\bbastard\b", r"\bslut\b", r"\bwhore\b",
    r"\bdick\b", r"\bcock\b", r"\bpussy\b",
]
ABUSE_REGEX = re.compile("|".join(ABUSE_PATTERNS), re.IGNORECASE)

LONG_MODE_KEYWORDS = (
    "detail", "details", "detailed", "full", "long", "poora", "pura",
    "step by step", "process", "guide", "all links", "links", "list",
)

AI_TRIGGER_REGEX = re.compile(r"^ai\b[:,\-\s]+(.+)$", re.IGNORECASE | re.DOTALL)

# RAM-only storage (no disk file or external DB)
chat_memory: Dict[int, Deque[Tuple[datetime, str, str]]] = {}
dm_memory: Dict[int, Deque[Tuple[str, str]]] = {}
user_last_query: Dict[int, float] = {}


def parse_allowlist(raw: str) -> Tuple[Set[int], Set[str]]:
    ids: Set[int] = set()
    usernames: Set[str] = set()
    for part in raw.split(","):
        item = part.strip()
        if not item:
            continue
        if item.startswith("@"):
            usernames.add(item[1:].lower())
        else:
            try:
                ids.add(int(item))
            except ValueError:
                usernames.add(item.lower())
    return ids, usernames


ALLOWED_DM_IDS, ALLOWED_DM_USERNAMES = parse_allowlist(ALLOWED_DM_ENTRIES_RAW)
ALLOWED_CHAT_IDS, ALLOWED_CHAT_USERNAMES = parse_allowlist(ALLOWED_CHAT_ENTRIES_RAW)


def is_dm_allowed(update: Update) -> bool:
    if not STRICT_ALLOWLIST:
        return True
    if not ALLOWED_DM_IDS and not ALLOWED_DM_USERNAMES:
        return False
    user = update.effective_user
    if not user:
        return False
    if user.id in ALLOWED_DM_IDS:
        return True
    if user.username and user.username.lower() in ALLOWED_DM_USERNAMES:
        return True
    return False


def is_chat_allowed(update: Update) -> bool:
    if not STRICT_ALLOWLIST:
        return True
    if not ALLOWED_CHAT_IDS and not ALLOWED_CHAT_USERNAMES:
        return False
    chat = update.effective_chat
    if not chat:
        return False
    if chat.id in ALLOWED_CHAT_IDS:
        return True
    if chat.username and chat.username.lower() in ALLOWED_CHAT_USERNAMES:
        return True
    return False


def wants_long_response(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in LONG_MODE_KEYWORDS)


def wants_links_directory(text: str) -> bool:
    low = text.lower()
    return any(
        k in low
        for k in (
            "all links", "sab link", "sari link", "website link", "portal link",
            "revaluation link", "result link", "exam form link", "links do", "link bhejo",
        )
    )


def split_telegram_html(text: str, limit: int = 3800) -> List[str]:
    if len(text) <= limit:
        return [text]
    chunks: List[str] = []
    current = ""
    for line in text.splitlines(keepends=True):
        if len(current) + len(line) > limit:
            if current:
                chunks.append(current.rstrip())
            current = line
        else:
            current += line
    if current:
        chunks.append(current.rstrip())
    return chunks


def now_ist() -> datetime:
    return datetime.now(IST)


def normalize_for_abuse_check(text: str) -> str:
    leet_map = str.maketrans(
        {"@": "a", "4": "a", "3": "e", "1": "i", "!": "i", "0": "o", "$": "s", "5": "s", "7": "t"}
    )
    cleaned = text.lower().translate(leet_map)
    cleaned = re.sub(r"[*_\-.+#~^|/\\]+", "", cleaned)
    cleaned = re.sub(r"(.)\1{2,}", r"\1\1", cleaned)
    return cleaned


def contains_abuse(text: str) -> bool:
    if not text:
        return False
    if ABUSE_REGEX.search(text.lower()):
        return True
    return bool(ABUSE_REGEX.search(normalize_for_abuse_check(text)))


def format_user_mention(update: Update) -> str:
    user = update.effective_user
    if not user:
        return "Member"
    if user.username:
        return f"@{user.username}"
    safe_name = (user.full_name or "Student").replace("<", "").replace(">", "")
    return f'<a href="tg://user?id={user.id}">{safe_name}</a>'


class ReusableThreadingHTTPServer(ThreadingHTTPServer):
    allow_reuse_address = True


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0"))
        if length > 0:
            self.rfile.read(length)
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.end_headers()
        self.wfile.write(b"OK")

    def log_message(self, format: str, *args) -> None:
        return


def start_temp_port_server() -> None:
    server = ReusableThreadingHTTPServer(("0.0.0.0", PORT), HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logger.info("Temp health server listening on port %s (IST)", PORT)


def get_two_day_messages(chat_id: int) -> List[Tuple[datetime, str, str]]:
    cutoff = now_ist() - timedelta(days=RETENTION_DAYS)
    buf = chat_memory.get(chat_id)
    if not buf:
        return []
    while buf and buf[0][0] < cutoff:
        buf.popleft()
    return list(buf)


def generate_gemini_answer(
    prompt: str,
    system_instruction: str,
    temperature: float = 0.45,
    max_tokens: int = 300,
) -> str:
    client = genai.Client(api_key=GEMINI_API_KEY)
    configs = [
        types.GenerateContentConfig(
            system_instruction=system_instruction,
            max_output_tokens=max_tokens,
            temperature=temperature,
            tools=[{"google_search": {}}],
        ),
        types.GenerateContentConfig(
            system_instruction=system_instruction,
            max_output_tokens=max_tokens,
            temperature=temperature,
        ),
    ]
    last_exc = None
    for cfg in configs:
        try:
            response = client.models.generate_content(
                model="gemini-3.5-flash-lite",
                contents=prompt,
                config=cfg,
            )
            text = (response.text or "").strip()
            if text:
                return text
        except Exception as exc:
            last_exc = exc
            continue
    raise last_exc if last_exc else RuntimeError("Empty Gemini response")


async def animate_typing_placeholder(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    reply_to_id: int,
    mention_html: str | None,
    stop_event: asyncio.Event,
) -> object:
    dots = [".", "..", "...", "...."]
    idx = 0
    prefix = f"{mention_html} " if mention_html else ""
    placeholder = await context.bot.send_message(
        chat_id=chat_id,
        text=f"{prefix}<i>Wait Batata Hunn {dots[0]}</i>",
        parse_mode=ParseMode.HTML,
        reply_to_message_id=reply_to_id,
    )
    while not stop_event.is_set():
        idx = (idx + 1) % len(dots)
        try:
            await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
            await placeholder.edit_text(
                f"{prefix}<i>Wait Batata Hunn {dots[idx]}</i>",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=0.9)
        except asyncio.TimeoutError:
            continue
    return placeholder


async def links_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _ = context
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return
    if chat.type == "private":
        if not is_dm_allowed(update):
            return
    elif not is_chat_allowed(update):
        return

    mention = format_user_mention(update) if chat.type != "private" else ""
    parts = split_telegram_html(MSBU_LINKS_DIRECTORY)
    for i, part in enumerate(parts):
        text = f"{mention}\n{part}" if (mention and i == 0) else part
        await msg.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id if i == 0 else None,
            disable_web_page_preview=True,
        )


async def handle_ai_question(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    question: str,
) -> None:
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or not chat:
        return
    if chat.type == "private":
        if not is_dm_allowed(update):
            return
    elif not is_chat_allowed(update):
        return

    mention = format_user_mention(update)
    question = question.strip()

    if contains_abuse(question):
        await msg.reply_text(
            f"{mention} Kripya abusive ya masked slang words ka use na karein 🙏",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )
        return

    now_ts = time.time()
    remaining = int(COOLDOWN_SECONDS - (now_ts - user_last_query.get(user.id, 0.0)))
    if remaining > 0:
        mins, secs = divmod(remaining, 60)
        await msg.reply_text(
            f"{mention} Kripya {mins}m {secs}s baad dobara poochhein ⏳",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )
        return

    if not question:
        await msg.reply_text(
            f"{mention} Use karein: <code>/ai apna sawal</code> ya <code>ai apna sawal</code> (ya <code>/links</code>)",
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
        )
        return

    if wants_links_directory(question):
        user_last_query[user.id] = now_ts
        await links_cmd(update, context)
        return

    user_last_query[user.id] = now_ts
    long_mode = wants_long_response(question)
    max_tokens = 800 if long_mode else 260

    recent = get_two_day_messages(chat.id)
    chat_snippet = (
        "\n".join(f"- [{ts.strftime('%d %b %I:%M %p IST')}] {s}: {t}" for ts, s, t in recent[-50:])
        if recent
        else "None"
    )

    stop_event = asyncio.Event()
    anim_task = asyncio.create_task(
        animate_typing_placeholder(context, chat.id, msg.message_id, mention, stop_event)
    )

    current_ist_str = now_ist().strftime("%d %b %Y, %I:%M %p IST")
    prompt = (
        f"Current Time: {current_ist_str}\n"
        f"Response Mode: {'DETAILED' if long_mode else 'SHORT'}\n"
        f"Student Question: {question}\n"
        f"Optional Group RAM Notes (use only if directly relevant):\n{chat_snippet}\n\n"
        "Answer accurately with search/official info + relevant links if helpful. "
        "Do NOT mention TC/CC/Degree/Marksheet/Migration unless directly asked."
    )

    try:
        answer = await asyncio.to_thread(
            generate_gemini_answer, prompt, SYSTEM_INSTRUCTION, 0.45, max_tokens
        )
    except Exception as exc:
        logger.exception("Gemini error: %s", exc)
        answer = "Abhi AI se jawab laane mein dikkat aa rahi hai, thodi der baad koshish karein 😅"
    finally:
        stop_event.set()
        placeholder = await anim_task

    safe_answer = answer.replace("<", "&lt;").replace(">", "&gt;")
    parts = split_telegram_html(f"{mention}\n{safe_answer}")
    try:
        await placeholder.edit_text(parts[0], parse_mode=ParseMode.HTML, disable_web_page_preview=True)
        for extra in parts[1:]:
            await msg.reply_text(extra, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except Exception:
        for i, part in enumerate(parts):
            await msg.reply_text(
                part,
                parse_mode=ParseMode.HTML,
                reply_to_message_id=msg.message_id if i == 0 else None,
                disable_web_page_preview=True,
            )


async def record_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat or chat.type not in ("group", "supergroup"):
        return
    if not is_chat_allowed(update):
        return

    content = (msg.text or msg.caption or "").strip()
    if not content or content.startswith("/"):
        return

    # Trigger AI only if the message begins with "ai <question>" / "AI <question>"
    match = AI_TRIGGER_REGEX.match(content)
    if match:
        await handle_ai_question(update, context, match.group(1))
        return

    if contains_abuse(content):
        logger.info("Skipped message by abuse filter in chat %s", chat.id)
        return

    now = now_ist()
    buf = chat_memory.setdefault(chat.id, deque(maxlen=MAX_CONTEXT_MESSAGES))
    sender = update.effective_user.full_name if update.effective_user else "Admin/Channel"
    buf.append((now, sender, content[:1500]))
    logger.info("Saved message to RAM (%s total): %s", len(buf), content[:60])


async def private_chat_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    msg = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not msg or not user or not chat or chat.type != "private":
        return
    if not is_dm_allowed(update):
        return

    text = (msg.text or msg.caption or "").strip()
    if not text or text.startswith("/"):
        return

    if contains_abuse(text):
        await msg.reply_text("Bhai thoda tameez se baat kar lein, slang/abuse allowed nahi hai 🙏")
        return

    if wants_links_directory(text):
        await links_cmd(update, context)
        return

    now_ts = time.time()
    remaining = int(COOLDOWN_SECONDS - (now_ts - user_last_query.get(user.id, 0.0)))
    if remaining > 0:
        mins, secs = divmod(remaining, 60)
        await msg.reply_text(f"Abhi Wait Karo, {mins}m {secs}s Baad ⏳ Reply De paunga 🙂 ")
        return

    user_last_query[user.id] = now_ts
    long_mode = wants_long_response(text)
    max_tokens = 750 if long_mode else 240

    history = dm_memory.setdefault(user.id, deque(maxlen=MAX_DM_TURNS))
    history_lines = "\n".join(f"{role}: {line}" for role, line in history) or "None"

    stop_event = asyncio.Event()
    anim_task = asyncio.create_task(
        animate_typing_placeholder(context, chat.id, msg.message_id, None, stop_event)
    )

    current_ist_str = now_ist().strftime("%d %b %Y, %I:%M %p IST")
    prompt = (
        f"Current Time: {current_ist_str}\n"
        f"Response Mode: {'DETAILED' if long_mode else 'SHORT'}\n"
        f"Recent DM turns:\n{history_lines}\n\n"
        f"User ({user.first_name or 'Student'}): {text}\n"
        "Reply like a friendly human senior/advisor with natural emojis."
    )

    try:
        answer = await asyncio.to_thread(
            generate_gemini_answer, prompt, DM_SYSTEM_INSTRUCTION, 0.6, max_tokens
        )
    except Exception as exc:
        logger.exception("DM Gemini error: %s", exc)
        answer = "Abhi net/API mein thodi dikkat aa rahi hai, thodi der baad try kar 😅"
    finally:
        stop_event.set()
        placeholder = await anim_task

    history.append(("User", text[:600]))
    history.append(("Bot", answer[:600]))
    try:
        await placeholder.edit_text(answer, disable_web_page_preview=True)
    except Exception:
        await msg.reply_text(answer, disable_web_page_preview=True)


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    _ = context
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return

    if chat.type == "private":
        if not is_dm_allowed(update):
            return
        await msg.reply_text(
            "Hey! Kaise ho? 😊 MSBU news, exam forms, results, revaluation ya links ke liye yahin poochh lo—ya /links bhejo."
        )
        return

    if not is_chat_allowed(update):
        return

    mention = format_user_mention(update)
    await msg.reply_text(
        f"{mention} Namaste! 👋 MSBU &amp; 503 Govt. P.G. College Dholpur assistant ready hai.\n"
        "Sawal ke liye <code>/ai &lt;sawal&gt;</code> ya <code>ai &lt;sawal&gt;</code>, sab links ke liye <code>/links</code>.",
        parse_mode=ParseMode.HTML,
        reply_to_message_id=msg.message_id,
    )


async def ai_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    question = " ".join(context.args).strip()
    await handle_ai_question(update, context, question)


def main() -> None:
    if not TELEGRAM_BOT_TOKEN or not GEMINI_API_KEY:
        raise RuntimeError("TELEGRAM_BOT_TOKEN aur GEMINI_API_KEY set karein.")

    os.environ["TZ"] = "Asia/Kolkata"
    if hasattr(time, "tzset"):
        time.tzset()

    start_temp_port_server()

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)

    app = ApplicationBuilder().token(TELEGRAM_BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start_cmd))
    app.add_handler(CommandHandler("links", links_cmd))
    app.add_handler(CommandHandler("AI", ai_cmd))
    app.add_handler(CommandHandler("ai", ai_cmd))
    app.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            private_chat_handler,
        )
    )
    app.add_handler(
        MessageHandler(
            (filters.ChatType.GROUPS) & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
            record_message,
        )
    )

    logger.info("Bot polling started...")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
