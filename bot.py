"""
Telegram Information & Educational Bot
Production-ready for Railway deployment.

Design decisions:
- Long polling (no public domain / webhook required)
- Content library hardcoded in content.py (no database, no user-submitted content)
- Daily scheduled push via JobQueue.run_daily()
- Strict compliance validation at import time
- Comprehensive error handling with RetryAfter support
"""

import logging
import asyncio
from datetime import time as dt_time

from telegram import Update, BotCommand
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.error import (
    TelegramError,
    RetryAfter,
    BadRequest,
    NetworkError,
)

from config import (
    TELEGRAM_BOT_TOKEN,
    ALLOWED_USER_IDS,
    PUSH_HOUR_UTC,
    PUSH_MINUTE_UTC,
    LOG_LEVEL,
)
from content import CONTENT_LIBRARY, validate_content

# ============================================================
# LOGGING
# ============================================================

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=getattr(logging, LOG_LEVEL.upper(), logging.INFO),
)
logger = logging.getLogger(__name__)

# ============================================================
# RETRY HELPER
# ============================================================

MAX_RETRY_AFTER_ATTEMPTS = 3


async def with_retry_after(coro_func, *args, **kwargs):
    """
    Wrap a Telegram Bot API coroutine to honor RetryAfter flood control.
    Sleeps for the server-specified retry_after and retries up to MAX attempts.
    """
    for attempt in range(MAX_RETRY_AFTER_ATTEMPTS):
        try:
            return await coro_func(*args, **kwargs)
        except RetryAfter as exc:
            wait_s = exc.retry_after
            logger.warning(
                "Telegram RetryAfter: sleeping %ss before retry (attempt %s/%s)",
                wait_s,
                attempt + 1,
                MAX_RETRY_AFTER_ATTEMPTS,
            )
            await asyncio.sleep(wait_s)
    # Final attempt — let exception propagate if it still fails
    return await coro_func(*args, **kwargs)


# ============================================================
# CONTENT SELECTION
# ============================================================

# Track last sent index to cycle through content deterministically
_last_content_index = -1


def get_next_content() -> dict:
    """Return the next content item in round-robin order."""
    global _last_content_index
    _last_content_index = (_last_content_index + 1) % len(CONTENT_LIBRARY)
    return CONTENT_LIBRARY[_last_content_index]


def format_content(item: dict) -> str:
    """Format a content item for Telegram message (plain text, no Markdown)."""
    return f"📘 {item['title']}\n\n{item['body']}\n\n— {item['category']}"


# ============================================================
# COMMAND HANDLERS
# ============================================================

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /start — send welcome message and latest content."""
    user = update.effective_user
    logger.info("User %s started the bot", user.id if user else "unknown")

    welcome = (
        "欢迎使用知识分享机器人。\n\n"
        "本机器人定期推送科学、技术、历史等领域的常识性信息，"
        "所有内容仅供信息参考，不构成任何形式的培训、教育或专业建议。\n\n"
        "可用命令：\n"
        "/start — 显示此消息\n"
        "/today — 获取今日知识\n"
        "/help — 查看帮助"
    )

    try:
        await with_retry_after(update.message.reply_text, welcome)
    except TelegramError as exc:
        logger.error("Failed to send welcome to %s: %s", user.id if user else "?", exc)


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /help — show available commands and policy notice."""
    help_text = (
        "📋 帮助\n\n"
        "/start — 欢迎信息\n"
        "/today — 获取一条知识内容\n"
        "/help — 本帮助信息\n\n"
        "ℹ️ 内容说明：\n"
        "本机器人分享的内容为通用常识，仅供信息参考。"
        "不提供课程、培训或任何形式的付费教育服务。"
        "不涉及政治、赌博、投资建议或健康产品推荐。"
    )
    try:
        await with_retry_after(update.message.reply_text, help_text)
    except TelegramError as exc:
        logger.error("Failed to send help: %s", exc)


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle /today — send one content item on demand."""
    item = get_next_content()
    text = format_content(item)

    # Defense-in-depth: re-validate before sending
    ok, reason = validate_content(text)
    if not ok:
        logger.error("Content validation failed at send time: %s", reason)
        try:
            await with_retry_after(
                update.message.reply_text,
                "内容暂时不可用，请稍后再试。",
            )
        except TelegramError:
            pass
        return

    try:
        await with_retry_after(update.message.reply_text, text)
    except TelegramError as exc:
        logger.error("Failed to send today content: %s", exc)


async def handle_unknown(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle non-command messages — politely redirect."""
    try:
        await with_retry_after(
            update.message.reply_text,
            "请使用 /today 获取知识内容，或 /help 查看可用命令。",
        )
    except TelegramError as exc:
        logger.error("Failed to send fallback: %s", exc)


# ============================================================
# SCHEDULED DAILY PUSH
# ============================================================

async def scheduled_daily_push(context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    JobQueue callback: send daily content to all known chats.
    Chat IDs are accumulated from /start and /today interactions.
    Stored in bot_data (in-memory) — acceptable for this use case.
    """
    item = get_next_content()
    text = format_content(item)

    ok, reason = validate_content(text)
    if not ok:
        logger.error("Scheduled content validation failed: %s", reason)
        return

    chat_ids = context.bot_data.get("chat_ids", set())
    if not chat_ids:
        logger.info("No chat IDs to push to yet")
        return

    success = 0
    failure = 0
    for chat_id in list(chat_ids):
        try:
            await with_retry_after(context.bot.send_message, chat_id=chat_id, text=text)
            success += 1
        except BadRequest as exc:
            # Chat may have blocked the bot or been deleted
            logger.warning("BadRequest for chat %s: %s", chat_id, exc)
            failure += 1
        except TelegramError as exc:
            logger.error("Failed to push to chat %s: %s", chat_id, exc)
            failure += 1

    logger.info("Daily push complete: %s success, %s failures", success, failure)


def record_chat_id(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Record chat ID for scheduled pushes. Respects ALLOWED_USER_IDS if set."""
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return

    if ALLOWED_USER_IDS is not None and user.id not in ALLOWED_USER_IDS:
        logger.debug("Ignoring chat from non-allowed user %s", user.id)
        return

    chat_ids = context.bot_data.setdefault("chat_ids", set())
    if chat.id not in chat_ids:
        chat_ids.add(chat.id)
        logger.info("Recorded chat %s (user %s)", chat.id, user.id)


# ============================================================
# GLOBAL ERROR HANDLER
# ============================================================

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Log all unhandled errors. Never crash the bot."""
    logger.error("Exception while handling an update:", exc_info=context.error)

    if isinstance(context.error, RetryAfter):
        wait_s = context.error.retry_after
        logger.warning("Unhandled RetryAfter: sleeping %ss", wait_s)
        await asyncio.sleep(wait_s)


# ============================================================
# APPLICATION SETUP
# ============================================================

def create_application() -> Application:
    app = (
        Application.builder()
        .token(TELEGRAM_BOT_TOKEN)
        .post_init(post_init)
        .build()
    )

    # Command handlers
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("help", cmd_help))
    app.add_handler(CommandHandler("today", cmd_today))

    # Fallback for non-command text
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_unknown))

    # Global error handler
    app.add_error_handler(error_handler)

    return app


async def post_init(application: Application) -> None:
    """Set bot commands menu and schedule daily push."""
    await application.bot.set_my_commands([
        BotCommand("start", "开始使用"),
        BotCommand("today", "获取今日知识"),
        BotCommand("help", "帮助信息"),
    ])

    # Schedule daily push
    job_queue = application.job_queue
    if job_queue is not None:
        job_queue.run_daily(
            scheduled_daily_push,
            time=dt_time(hour=PUSH_HOUR_UTC, minute=PUSH_MINUTE_UTC, tzinfo=None),
            name="daily_knowledge_push",
        )
        logger.info(
            "Scheduled daily push at %02d:%02d UTC",
            PUSH_HOUR_UTC,
            PUSH_MINUTE_UTC,
        )
    else
