import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN = os.getenv("BOT_TOKEN")

DOWNLOADS_PATH = os.getenv("DOWNLOADS_PATH", "/dev/shm/")
if not DOWNLOADS_PATH.endswith("/"):
    DOWNLOADS_PATH += "/"
os.makedirs(DOWNLOADS_PATH, exist_ok=True)
DOWNLOADS_RETRIES = int(os.getenv("DOWNLOADS_RETRIES", 3))
DOWNLOADS_DELAY = int(os.getenv("DOWNLOADS_DELAY", 3))
# Telegram Bot API upload limit is ~50 MB; keep a safety margin.
MAX_FILE_SIZE_MB = int(os.getenv("MAX_FILE_SIZE_MB", 45))
MAX_FILE_SIZE = MAX_FILE_SIZE_MB * 1024 * 1024

OPENAI_SPEECH_API_KEY = os.getenv("OPENAI_SPEECH_API_KEY")
OPENAI_SPEECH_MODEL = os.getenv("OPENAI_SPEECH_MODEL", "whisper-1")

OPENAI_LLM_API = os.getenv("OPENAI_LLM_API")
OPENAI_MODEL = os.getenv("OPENAI_MODEL") or os.getenv("OPENAI_LLM_MODEL", "gpt-5-nano")
LLM_MASTER_PROMPT = os.getenv("LLM_MASTER_PROMPT")