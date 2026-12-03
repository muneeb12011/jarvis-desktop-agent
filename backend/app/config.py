"""
Central configuration. Every knob lives here and is read from backend/.env,
so no other module calls os.environ directly.
"""

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BACKEND_DIR = Path(__file__).resolve().parent.parent
# Installed builds keep the database, logs, keys and plugins in %APPDATA%\Jarvis (JARVIS_DATA_DIR) so an
# update or reinstall never touches them. A source checkout keeps everything inside backend/ as before.
DATA_DIR = Path(os.environ["JARVIS_DATA_DIR"]) if os.environ.get("JARVIS_DATA_DIR") else BACKEND_DIR
DATA_DIR.mkdir(parents=True, exist_ok=True)
ENV_FILE = DATA_DIR / ".env"
load_dotenv(ENV_FILE)
if DATA_DIR != BACKEND_DIR:
    load_dotenv(BACKEND_DIR / ".env")  # defaults shipped with the app; the user's file wins

# API keys are kept encrypted (Windows DPAPI) in keys.vault, not in .env. Decrypt them into the environment
# before anything below reads them, so every module finds its key exactly where it always did.
from . import keystore as _keystore  # noqa: E402

_keystore.load_into_env(DATA_DIR, ENV_FILE)


def _get(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _get_bool(name: str, default: bool) -> bool:
    raw = _get(name, "")
    if not raw:
        return default
    return raw.lower() in ("1", "true", "yes", "on")


def _get_int(name: str, default: int) -> int:
    try:
        return int(_get(name, str(default)))
    except ValueError:
        return default


# ---------- Identity ----------
USER_NAME = _get("JARVIS_USER_NAME", "")  # e.g. "Sam"
# What the assistant is called: in the HUD, in what it says, and as the wake word. Folders, environment
# variables and the installer keep their internal names, so changing this never moves or loses data.
ASSISTANT_NAME = (_get("JARVIS_NAME", "Zuvo") or "Zuvo").strip()
# What you speak to him in: "en" (English) or "ur" (Urdu). Speech is always heard as that one language, because
# letting the speech engine guess between the two kept turning English into made-up Urdu. "ur" switches speech
# recognition to a multilingual model, so the first start downloads it. The old "mix" setting now means English.
LANGUAGE = (_get("JARVIS_LANGUAGE", "en") or "en").strip().lower()
if LANGUAGE not in ("en", "ur"):
    LANGUAGE = "en"
# Other spellings the speech engine may write when it hears the name, comma separated (e.g. "mushir,mushear").
# "characters" (the desk bot in Work and the full-body person in Talk) or "classic" (the old reactor). Restart after changing.
UI_STYLE = (_get("JARVIS_UI", "characters") or "characters").strip().lower()
WAKE_ALIASES = [a.strip() for a in _get("JARVIS_WAKE_ALIASES", "").split(",") if a.strip()]
USER_TITLE = _get(
    "JARVIS_USER_TITLE", ""
)  # an optional way to address you ("sir"); empty = just your name now and then
HOME_CITY = _get("JARVIS_CITY", "")  # default city for weather
# Names, brands and words the speech recogniser should expect (comma separated), e.g. "Sam, Shopify, Lahore".
STT_WORDS = _get("JARVIS_STT_WORDS", "")

# ---------- Brain ----------
# Comma-separated, tried in order. If one is rate-limited or down, the next
# one takes over mid-conversation.
# Options: gemini, anthropic, openai, deepseek, groq, openrouter, mistral, cerebras, xai, together, ollama
LLM_PROVIDERS = [p.strip() for p in _get("LLM_PROVIDERS", "gemini,ollama").split(",") if p.strip()]
# Brains you switched off in Settings while keeping their key: never used as automatic backups.
LLM_OFF = [p.strip() for p in _get("LLM_OFF", "").split(",") if p.strip()]

GEMINI_API_KEY = _get("GEMINI_API_KEY")
GEMINI_MODEL = _get("GEMINI_MODEL", "gemini-2.5-flash")
# Extra models to rotate through when one hits its daily free quota (others are auto-discovered).
GEMINI_FALLBACK_MODELS = [m.strip() for m in _get("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()]

# Any OpenAI-compatible endpoint: OpenAI, Groq, OpenRouter, LM Studio, etc.
OPENAI_API_KEY = _get("OPENAI_API_KEY")
OPENAI_BASE_URL = _get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
OPENAI_MODEL = _get("OPENAI_MODEL", "gpt-4o-mini")

# Claude (native Anthropic API, not the OpenAI-compatible layer, so tool calling stays reliable).
ANTHROPIC_API_KEY = _get("ANTHROPIC_API_KEY")
ANTHROPIC_MODEL = _get("ANTHROPIC_MODEL", "claude-sonnet-5-5")
ANTHROPIC_MAX_TOKENS = _get_int("ANTHROPIC_MAX_TOKENS", 4096)

# Ready-made OpenAI-compatible providers: paste a key and they work. Each has its own key, so
# several can sit in LLM_PROVIDERS at once and fail over to each other.
DEEPSEEK_API_KEY = _get("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = _get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
DEEPSEEK_MODEL = _get("DEEPSEEK_MODEL", "deepseek-chat")

GROQ_API_KEY = _get("GROQ_API_KEY")  # free tier: https://console.groq.com
GROQ_BASE_URL = _get("GROQ_BASE_URL", "https://api.groq.com/openai/v1").rstrip("/")
GROQ_MODEL = _get("GROQ_MODEL", "openai/gpt-oss-120b")  # Groq retired the Llama 3.x ids

OPENROUTER_API_KEY = _get("OPENROUTER_API_KEY")  # has free models: https://openrouter.ai
OPENROUTER_BASE_URL = _get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
OPENROUTER_MODEL = _get("OPENROUTER_MODEL", "openai/gpt-4o-mini")

MISTRAL_API_KEY = _get("MISTRAL_API_KEY")  # free "Experiment" plan: https://console.mistral.ai
MISTRAL_BASE_URL = _get("MISTRAL_BASE_URL", "https://api.mistral.ai/v1").rstrip("/")
MISTRAL_MODEL = _get("MISTRAL_MODEL", "mistral-medium-latest")

CEREBRAS_API_KEY = _get("CEREBRAS_API_KEY")  # free tier, very fast: https://cloud.cerebras.ai
CEREBRAS_BASE_URL = _get("CEREBRAS_BASE_URL", "https://api.cerebras.ai/v1").rstrip("/")
CEREBRAS_MODEL = _get("CEREBRAS_MODEL", "gpt-oss-120b")

XAI_API_KEY = _get("XAI_API_KEY")  # Grok, paid: https://console.x.ai
XAI_BASE_URL = _get("XAI_BASE_URL", "https://api.x.ai/v1").rstrip("/")
XAI_MODEL = _get("XAI_MODEL", "grok-4-fast")

TOGETHER_API_KEY = _get("TOGETHER_API_KEY")  # open models, pay as you go: https://api.together.ai
TOGETHER_BASE_URL = _get("TOGETHER_BASE_URL", "https://api.together.xyz/v1").rstrip("/")
TOGETHER_MODEL = _get("TOGETHER_MODEL", "meta-llama/Llama-3.3-70B-Instruct-Turbo")

OLLAMA_HOST = _get("OLLAMA_HOST", "http://localhost:11434").rstrip("/")
# Must be a model with tool-calling support (llama3.1, qwen2.5, qwen3...).
OLLAMA_TEXT_MODEL = _get("OLLAMA_TEXT_MODEL", "qwen2.5:7b")
# Optional vision model used only to describe screenshots when Ollama is the
# active brain (qwen2.5vl, llava, moondream...).
OLLAMA_VISION_MODEL = _get("OLLAMA_VISION_MODEL", "qwen2.5vl:3b")

LLM_TIMEOUT_SECONDS = _get_int("LLM_TIMEOUT_SECONDS", 60)
# A model that has not answered in this long is moved past, unless it is the last one left (which gets the full
# timeout). One hung model used to cost a full minute before the next was even tried.
LLM_FAST_FAIL_SECONDS = _get_int("LLM_FAST_FAIL_SECONDS", 20)

# ---------- Agent ----------
MAX_AGENT_STEPS = _get_int("JARVIS_MAX_STEPS", 30)
# Posting comments for the user. Review ON asks for one approval before a batch goes out under their name.
COMMENT_REVIEW = _get("JARVIS_COMMENT_REVIEW", "on").lower() != "off"
# Pause between two comments on the same site, in seconds (low,high), picked at random each time. Posting many
# comments back to back is what gets accounts limited; 0,0 turns the pause off.
COMMENT_GAP = _get("JARVIS_COMMENT_GAP_SECONDS", "6,12")
COMMENT_ITEM_TIMEOUT = _get_int("JARVIS_COMMENT_ITEM_TIMEOUT", 150)  # seconds one comment may take before it is skipped
# Background jobs: how many run at once, and how long one may work (time spent paused or waiting for you to
# approve something doesn't count) before Zuvo stops it and reports what it got done.
MAX_JOBS = max(1, min(8, _get_int("JARVIS_MAX_JOBS", 3)))
JOB_TIMEOUT_MIN = max(1, _get_int("JARVIS_JOB_TIMEOUT_MIN", 45))
# strict = confirm every action that changes something
# normal = confirm risky things (shell writes, closing apps, overwriting files)
# off    = never ask (not recommended)
CONFIRM_LEVEL = _get("JARVIS_CONFIRM_LEVEL", "normal").lower()
# auto = after tasks that changed something, a second pass checks it really worked; off = never
VERIFY = _get("JARVIS_VERIFY", "auto").lower()
# Proof-of-work (proofwork.py): rehearse changes on shadow copies, have an independent checker judge the evidence, and
# apply only what you approve on the proof card. off | auto | always
PROOF_MODE = _get("JARVIS_PROOF", "auto").lower()
# Request traces (tracing.py, the HUD's Trace view): on | off. Off stores nothing; IDs still flow.
TRACE_MODE = _get("JARVIS_TRACE", "on").lower()
# Work in the background (BACKGROUND.md): UI Automation instead of the mouse, Zuvo's own Chrome window for web work,
# real input only after you pause. Settings > "Work in the background".
BACKGROUND_MODE = _get("JARVIS_BACKGROUND", "off").lower()
# Speed and token engine (SPEED-ENGINE.md): a cheaper model for routine steps, the strong one for hard steps.
# on | off. FAST_MODEL / STRONG_MODEL: "" = automatic, or "model" / "provider:model" (Settings > Speed).
SPEED_ROUTER = _get("JARVIS_ROUTER", "on").lower()
FAST_MODEL = _get("JARVIS_FAST_MODEL", "")
STRONG_MODEL = _get("JARVIS_STRONG_MODEL", "")
# Read apps as text (UI Automation) instead of sending a screenshot when the text is enough: on | off.
TEXT_FIRST = _get("JARVIS_TEXT_FIRST", "on").lower()
# Phase 2 (INJECTION-DEFENSE.md): provenance + capabilities + the deterministic policy engine. "off" falls back to
# the previous guard.gate + policy.decide path exactly. Only settable in .env, never from a request.
POLICY_ENGINE = _get("JARVIS_POLICY_ENGINE", "on").lower() not in ("off", "0", "false", "no")
# Apply a rehearsal without asking when the checker passed and it only adds new files (never changes or removes any).
# The compiler (compiler.py): after the same kind of request has worked this many times, it becomes a script
# that runs with no model call. JARVIS_COMPILER=off turns that off.
COMPILE_AFTER = _get_int("JARVIS_COMPILE_AFTER", 3)
COMPILER = _get("JARVIS_COMPILER", "on").lower()
# The benchmark (bench.py): "HH:MM" runs it each night at that time when the PC is idle; "off" only on request.
BENCH_NIGHTLY = _get("JARVIS_BENCH_NIGHTLY", "off")
BENCH_PACE = float(_get("JARVIS_BENCH_PACE", "0") or 0)  # seconds between tasks (free-tier keys allow few calls a minute)
PROOF_AUTOCOMMIT = _get("JARVIS_PROOF_AUTOCOMMIT", "off").lower() in ("1", "on", "true", "yes")
CONFIRM_TIMEOUT_SECONDS = _get_int("JARVIS_CONFIRM_TIMEOUT", 60)

# ---------- Voice ----------
# STT: "whisper" (local faster-whisper, needs requirements-voice.txt),
#      "gemini" (sends audio to Gemini), or "auto" (whisper if installed).
STT_ENGINE = _get("JARVIS_STT", "auto").lower()
WHISPER_MODEL = _get(
    "JARVIS_WHISPER_MODEL", "base.en" if LANGUAGE == "en" else "small"
)  # tiny.en uses about half the memory, base.en hears better
# The speech model takes a few hundred MB while loaded. After this many idle minutes it is released, and it comes
# back the moment you start talking. 0 keeps it loaded for good.
WHISPER_UNLOAD_MIN = max(0, _get_int("JARVIS_WHISPER_UNLOAD_MIN", 15))
# CPU threads for transcription: 0 = a sensible share of the machine (up to 4), so a sentence never hogs every core.
WHISPER_THREADS = max(0, _get_int("JARVIS_WHISPER_THREADS", 0))
# TTS: edge-tts neural voices. en-GB-RyanNeural is the closest to the films.
# A warm, conversational voice by default. In Urdu/English mode the English parts use an Indian-English voice
# (closest in sound to the Urdu voice), and the Urdu parts use TTS_VOICE_UR. Preview others in Settings.
TTS_VOICE = _get("JARVIS_TTS_VOICE", "en-US-AndrewNeural" if LANGUAGE == "en" else "en-IN-PrabhatNeural")
TTS_VOICE_UR = _get("JARVIS_TTS_VOICE_UR", "ur-PK-AsadNeural")
TTS_RATE = _get("JARVIS_TTS_RATE", "+4%")
TTS_ENABLED = _get_bool("JARVIS_TTS", True)

# ---------- Security ----------
AUTH_TOKEN = _get("JARVIS_AUTH_TOKEN")

# ---------- Phone app ----------
# The phone companion is served on its own port, separate from the HUD's 127.0.0.1:8000, and only answers paired
# phones (one token per phone, made when you scan the pairing QR code in Settings > Phone). Off until you turn it
# on there; JARVIS_MOBILE=on/off overrides that switch.
MOBILE = _get("JARVIS_MOBILE", "").lower()
MOBILE_PORT = _get_int("JARVIS_MOBILE_PORT", 8787)
# lan = reachable from your Wi-Fi (and Tailscale); local = this PC only, for use behind `tailscale serve` or a tunnel.
MOBILE_BIND = (_get("JARVIS_MOBILE_BIND", "lan") or "lan").lower()
# Your own HTTPS address in front of the phone port (a Cloudflare tunnel, a reverse proxy). Tailscale is detected.
MOBILE_PUBLIC_URL = _get("JARVIS_MOBILE_PUBLIC_URL", "").rstrip("/")
# Extra host names the phone port answers to, comma separated; "*.example.com" matches subdomains.
MOBILE_HOSTS = [h.strip().lower() for h in _get("JARVIS_MOBILE_HOSTS", "").split(",") if h.strip()]
# HTTPS on your Wi-Fi (on by default): phone browsers only allow the microphone, installing and notifications on
# https, and it keeps others on the same Wi-Fi from reading the traffic. Zuvo makes its own certificate for this PC
# (see phone_tls.py); plain http on MOBILE_PORT then only redirects there.
MOBILE_TLS = _get_bool("JARVIS_MOBILE_TLS", True)
MOBILE_TLS_PORT = _get_int("JARVIS_MOBILE_TLS_PORT", 8788)
# Whether "work without asking" can be switched on from a phone. Off: a lost phone can't turn approvals off.
MOBILE_ALLOW_AUTONOMY = _get_bool("JARVIS_MOBILE_ALLOW_AUTONOMY", False)
PUSH_CONTACT = _get("JARVIS_PUSH_CONTACT", "mailto:jarvis@example.com")

# ---------- Storage ----------
MEMORY_DB_PATH = DATA_DIR / "memory.db"
LOG_DB_PATH = DATA_DIR / "agent_log.db"
LOG_LEVEL = _get("LOG_LEVEL", "INFO").upper()


def active_assistant_name() -> str:
    return "Zuvo"


def address() -> str:
    """How Zuvo addresses the user in speech."""
    # Never empty: other code writes sentences like "Stopped, {address}." Setting JARVIS_USER_NAME makes it your name.
    return USER_TITLE or USER_NAME or "sir"
