import asyncio
import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Deque, Dict, List, Optional, Set, Tuple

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

# Exact group-wise systematic MSBU links (NO extra or invented URLs)
LINK_GROUPS: Dict[str, str] = {
    "latest_news": (
        "📌 <b>MSBU Latest News &amp; Notices</b>\n\n"
        "• Latest Updates: https://msbrijuniversity.ac.in/latest-updates/\n\n"
        "• Exam Form &amp; Notices 2027: https://msbuexam.org/"
    ),
    "exam_form_2027": (
        "📌 <b>Exam Form 2027</b>\n\n"
        "• Main Portal: https://msbuexam.org/vcnt.php\n\n"
        "• Student Profile Login 2026: https://msbuexam.org/alreadyformno.php\n\n"
        "• NC Student Profile Login 2027: https://msbuexam.org/NcRegi/alreadyformno.php\n\n"
        "• New NC Registration 2027: https://msbuexam.org/NcRegi/NEwRegREgi.php\n\n"
        "• Registration Correction (Old): https://msbuexam.org/OLDSemRegi/alreadyformno.php\n\n"
        "• Existing Sem Registration 2027: https://msbuexam.org/OLDSemRegi/getRoll.php"
    ),
    "old_portal_2025_26": (
        "📌 <b>Old Portal (2025-26)</b>\n\n"
        "• Old Website: https://msbu.in/\n\n"
        "• Exam Form Login 2025: https://erp.msbu.in/\n\n"
        "• Profile Login 2025: https://erp.msbu.in/Account/Login"
    ),
    "revaluation_2026": (
        "📌 <b>Revaluation Panel 2026</b>\n\n"
        "• Home: https://msbuexam.org/mSbuREvaL/HsPage.php\n\n"
        "• Apply Form: https://msbuexam.org/mSbuREvaL/adselcolclass.php\n\n"
        "• Re-Print Form: https://msbuexam.org/mSbuREvaL/getRollRePrint.php\n\n"
        "• Forgot Form No.: https://msbuexam.org/mSbuREvaL/gettokensRePrint.php"
    ),
    "results_2026": (
        "📌 <b>Result Panel 2026</b>\n\n"
        "• Panel: https://msbuexam.org/mSbuReSult/adselcolclass.php\n\n"
        "• Direct POST Result: https://msbuexam.org/mSbuReSult/getForMResUlt.php"
    ),
    "archive_2024_25": (
        "📌 <b>Old Results Archive (2024-25)</b>\n\n"
        "• All Old Results: https://msduexam.co.in/MsbuResult.aspx\n\n"
        "• Campus/NEP &amp; Semester: https://msduexam.co.in/MsbuSemesterResult.aspx\n\n"
        "• Annual &amp; Other: https://msduexam.co.in/MsbuYearlyResult.aspx"
    ),
    "registration_id": (
        "📌 <b>Find Registration ID</b>\n\n"
        "• Portal: https://msbuexam.org/StSticTCntAlL/FindForm.php"
    ),
    "official_home": (
        "📌 <b>MSBU Official Website</b>\n\n"
        "• Home: https://msbrijuniversity.ac.in/\n\n"
        "• Latest Updates: https://msbrijuniversity.ac.in/latest-updates/"
    ),
    "community_desk": (
        "📌 <b>App, Channels &amp; Study Desk</b>\n\n"
        "• MY College App (Dholpur 328001): https://play.google.com/store/apps/details?id=com.mycollege.rudra\n\n"
        "• Telegram Broadcast: https://t.me/msbueductionnewsrajasthan\n\n"
        "• WhatsApp Channel: https://whatsapp.com/channel/0029Van2zcY6rsQnixncoG2m\n\n"
        "• Telegram Discussion: https://t.me/mharajasurjaml\n\n"
        "• Study Desk: https://MsbuExam.TheSumitSharma.in/"
    ),
}

LINK_CATALOG_SUMMARY = {
    "latest_news": "MSBU latest news, updates, notices, official exam form website 2027",
    "exam_form_2027": "Exam form 2027, student profile login 2026, NC student login/registration 2027, correction, sem registration",
    "old_portal_2025_26": "Old MSBU website 2025-26 (2-sem), ERP exam form login 2025, ERP profile login 2025",
    "revaluation_2026": "Revaluation panel 2026, apply reval form, re-print reval form, forgot form number",
    "results_2026": "Result panel 2026, direct POST result class wise",
    "archive_2024_25": "Old results 2024-25, Campus/NEP semester result archive, annual/other result archive",
    "registration_id": "Find registration ID / form number",
    "official_home": "Official MSBU Bharatpur main website home",
    "community_desk": "MY College App Dholpur, Telegram broadcast channel, WhatsApp channel, Telegram discussion group, Study Desk website",
}

ALL_LINKS_ORDERED_KEYS = [
    "latest_news",
    "exam_form_2027",
    "old_portal_2025_26",
    "revaluation_2026",
    "results_2026",
    "archive_2024_25",
    "registration_id",
    "official_home",
    "community_desk",
]

DOC_RULES_ON_DEMAND = (
    "College Offline/Admin Rules (ONLY when asked about Degree, TC, CC, Marksheet, or Migration):\n"
    "- Degree: Fee 100/200, Same Day, Original Candidate only, Vivekanand Auditorium counter (10 AM - 4 PM), Docs: Final year original marksheet + ID proof, Note: Available till 2025[span_6](start_span)[span_6](end_span).\n"
    "- TC & CC: Fee Rs 50, 2 working days, Regular students only, Docs: Photocopy of all-year original marksheets + College ID[span_7](start_span)[span_7](end_span)[span_8](start_span)[span_8](end_span).\n"
    "- Marksheet: Free, Same days (2 months after result), Vivekanand Auditorium / Teinset (10 AM - 4 PM), Docs: Admit card/result copy[span_9](start_span)[span_9](end_span)[span_10](start_span)[span_10](end_span).\n"
    "- Migration: Free, 3-7 working days, final-year passed only; University se hi milta hai, college mein nahi[span_11](start_span)[span_11](end_span)."
)

SYSTEM_INSTRUCTION = (
    "Purpose: MSBU Bharatpur student assistant for news, exam forms, results, revaluation, doubts, and college queries.\n"
    "Owner/Dev: Ismit Sharma | Team: Dholpur Technical Team 328001 (@Prince_rj11, @Sumitt_Sharmaa).\n"
    "STRICT RULE: NEVER invent, guess, or output URLs on your own. Link selection is handled strictly from saved keys.\n"
    "STRICT ANTI-LOOP RULE: NEVER bring up TC/CC/Degree/Marksheet/Migration unless explicitly asked.\n"
    "LENGTH RULE: Default SHORT (2-4 crisp lines). Detailed only if requested.\n"
    "STYLE: Natural Hinglish/Hindi, IST (UTC+5:30), relevant emojis.\n"
    f"{DOC_RULES_ON_DEMAND}"
)

DM_SYSTEM_INSTRUCTION = (
    "Role: Friendly human-like senior/advisor in 1-on-1 DM for MSBU & 503-Govt. P.G. College Dholpur students[span_12](start_span)[span_12](end_span)[span_13](start_span)[span_13](end_span)[span_14](start_span)[span_14](end_span)[span_15](start_span)[span_15](end_span).\n"
    "STRICT RULE: NEVER invent URLs. Link selection is handled strictly from saved keys.\n"
    "STRICT ANTI-LOOP RULE: Do NOT mention TC/CC/Migration/offline office rules unless asked[span_16](start_span)[span_16](end_span)[span_17](start_span)[span_17](end_span)[span_18](start_span)[span_18](end_span)[span_19](start_span)[span_19](end_span).\n"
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
    "step by step", "process", "guide",
)
AI_TRIGGER_REGEX = re.compile(r"^ai\b[:,\-\s]+(.+)$", re.IGNORECASE | re.DOTALL)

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


def split_telegram_html(text: str, limit: int = 3800) -> List[str]:
    if len(text) <= limit:
        return [text]
    chunks: List[str] = []
    current = ""
    for block in text.split("\n\n\n"):
        candidate = block if not current else f"{current}\n\n\n{block}"
        if len(candidate) > limit:
            if current:
                chunks.append(current)
            current = block
        else:
            current = candidate
    if current:
        chunks.append(current)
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
    max_tokens: int = 260,
) -> str:
    client = genai.Client(api_key=GEMINI_API_KEY)
    response = client.models.generate_content(
        model="gemini-3.5-flash-lite",
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system_instruction,
            max_output_tokens=max_tokens,
            temperature=temperature,
        ),
    )
    return (response.text or "Jawab taiyaar nahi ho saka.").strip()


def ai_select_link_keys(user_query: str) -> List[str]:
    """Use Gemini ONLY to pick matching saved link group keys (no URL generation, no web search)."""
    client = genai.Client(api_key=GEMINI_API_KEY)
    selector_prompt = (
        "You are a strict classifier. Given a student message, decide if they are asking for any MSBU links/portals/channels/app.\n"
        f"Available keys and descriptions:\n{json.dumps(LINK_CATALOG_SUMMARY, indent=2)}\n\n"
        "Rules:\n"
        "- If they ask for ALL links/directory, return all keys.\n"
        "- If they ask for specific links (even with typos/Hinglish), return ONLY the most relevant keys (max 3).\n"
        "- If they are NOT asking for any link/portal/website/channel/app, return an empty list [].\n"
        "- Reply ONLY with a valid JSON array of strings, e.g. [\"revaluation_2026\"] or [].\n\n"
        f"Student message: {user_query}"
    )
    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash-lite",
            contents=selector_prompt,
            config=types.GenerateContentConfig(
                max_output_tokens=80,
                temperature=0.0,
            ),
        )
        raw = (response.text or "[]").strip()
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.IGNORECASE).strip()
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [k for k in parsed if isinstance(k, str) and k in LINK_GROUPS]
    except Exception as exc:
        logger.warning("AI link selector fallback: %s", exc)
    return []


async def resolve_matched_links_html(text: str) -> Optional[str]:
    low = text.lower()
    if any(k in low for k in ("all links", "sab link", "sari link", "full links", "directory")):
        return "\n\n\n".join(LINK_GROUPS[k] for k in ALL_LINKS_ORDERED_KEYS)
    selected_keys = await asyncio.to_thread(ai_select_link_keys, text)
    if not selected_keys:
        return None
    unique_keys = list(dict.fromkeys(selected_keys))
    return "\n\n\n".join(LINK_GROUPS[k] for k in unique_keys)


async def animate_typing_placeholder(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    reply_to_id: int,
    mention_html: Optional[str],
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


async def send_links_chunks(
    update: Update,
    links_html: str,
    mention_html: Optional[str] = None,
) -> None:
    msg = update.effective_message
    if not msg:
        return
    parts = split_telegram_html(links_html)
    for i, part in enumerate(parts):
        text = f"{mention_html}\n\n{part}" if (mention_html and i == 0) else part
        await msg.reply_text(
            text,
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id if i == 0 else None,
            disable_web_page_preview=True,
        )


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

    mention = format_user_mention(update) if chat.type != "private" else None
    all_links = "\n\n\n".join(LINK_GROUPS[k] for k in ALL_LINKS_ORDERED_KEYS)
    await send_links_chunks(update, all_links, mention_html=mention)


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

    matched_links = await resolve_matched_links_html(question)
    if matched_links:
        user_last_query[user.id] = now_ts
        await send_links_chunks(
            update,
            matched_links,
            mention_html=mention if chat.type != "private" else None,
        )
        return

    user_last_query[user.id] = now_ts
    long_mode = wants_long_response(question)
    max_tokens = 750 if long_mode else 240

    recent = get_two_day_messages(chat.id)
    chat_snippet = (
        "\n".join(f"- [{ts.strftime('%d %b %I:%M %p IST')}] {s}: {t}" for ts, s, t in recent[-50:])
        if recent
        else "None"
    )

    stop_event = asyncio.Event()
    anim_task = asyncio.create_task(
        animate_typing_placeholder(
            context,
            chat.id,
            msg.message_id,
            mention if chat.type != "private" else None,
            stop_event,
        )
    )

    current_ist_str = now_ist().strftime("%d %b %Y, %I:%M %p IST")
    prompt = (
        f"Current Time: {current_ist_str}\n"
        f"Response Mode: {'DETAILED' if long_mode else 'SHORT'}\n"
        f"Student Question: {question}\n"
        f"Optional Group RAM Notes (use only if directly relevant):\n{chat_snippet}\n\n"
        "Answer concisely without inventing any URLs."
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
    final_html = f"{mention}\n{safe_answer}" if chat.type != "private" else safe_answer
    try:
        await placeholder.edit_text(final_html, parse_mode=ParseMode.HTML, disable_web_page_preview=True)
    except Exception:
        await msg.reply_text(
            final_html,
            parse_mode=ParseMode.HTML,
            reply_to_message_id=msg.message_id,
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

    now_ts = time.time()
    remaining = int(COOLDOWN_SECONDS - (now_ts - user_last_query.get(user.id, 0.0)))
    if remaining > 0:
        mins, secs = divmod(remaining, 60)
        await msg.reply_text(f"Abhi Wait Karo, {mins}m {secs}s Baad ⏳ Reply De paunga 🙂 ")
        return

    matched_links = await resolve_matched_links_html(text)
    if matched_links:
        user_last_query[user.id] = now_ts
        await send_links_chunks(update, matched_links)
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
        "Reply like a friendly human senior/advisor with natural emojis and no invented URLs."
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
        f"{mention} Namaste! 👋 MSBU &amp; 503 Govt. P.G. College Dholpur assistant ready hai[span_20](start_span)[span_20](end_span)[span_21](start_span)[span_21](end_span)[span_22](start_span)[span_22](end_span)[span_23](start_span)[span_23](end_span).\n"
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
