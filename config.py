import os
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
if not TELEGRAM_BOT_TOKEN:
    raise ValueError("TELEGRAM_BOT_TOKEN environment variable is required")

# Optional: whitelist user IDs (comma-separated). Empty = public bot (read-only push)
ALLOWED_USER_IDS_RAW = os.getenv("ALLOWED_USER_IDS", "")
ALLOWED_USER_IDS = (
    set(int(uid.strip()) for uid in ALLOWED_USER_IDS_RAW.split(",") if uid.strip())
    if ALLOWED_USER_IDS_RAW
    else None
)

# Daily push time (UTC). Adjust based on target audience timezone.
PUSH_HOUR_UTC = int(os.getenv("PUSH_HOUR_UTC", "9"))
PUSH_MINUTE_UTC = int(os.getenv("PUSH_MINUTE_UTC", "0"))

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")
