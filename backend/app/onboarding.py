"""
First-run setup: what the HUD's welcome wizard reads and writes.

Keys and identity live in the .env file in the data folder (so they survive
updates); the wizard writes them there and applies them immediately, without
a restart.
"""

from __future__ import annotations

import logging
import os
import re

import requests

from . import config, keystore, memory, model_catalog, providers, user_profile

logger = logging.getLogger(__name__)

_ENV_KEYS = {
    "gemini_key": ("GEMINI_API_KEY", "GEMINI_API_KEY"),
    "user_name": ("JARVIS_USER_NAME", "USER_NAME"),
    "user_title": ("JARVIS_USER_TITLE", "USER_TITLE"),
    "city": ("JARVIS_CITY", "HOME_CITY"),
}

# Every brain Zuvo can think with. `key_attr` is None for providers that need no key (local Ollama).
# `base_editable` lets the user point the provider at their own endpoint (LM Studio, vLLM, a remote Ollama).
PROVIDERS: list[dict] = [
    {
        "id": "gemini",
        "label": "Google Gemini",
        "free": True,
        "key_attr": "GEMINI_API_KEY",
        "key_env": "GEMINI_API_KEY",
        "model_attr": "GEMINI_MODEL",
        "model_env": "GEMINI_MODEL",
        "default_model": "gemini-2.5-flash",
        "base_attr": None,
        "base_env": None,
        "base_editable": False,
        "key_url": "https://aistudio.google.com/apikey",
        "note": "Free tier with daily limits. Zuvo rotates between Flash models when one runs out.",
    },
    {
        "id": "groq",
        "label": "Groq",
        "free": True,
        "key_attr": "GROQ_API_KEY",
        "key_env": "GROQ_API_KEY",
        "model_attr": "GROQ_MODEL",
        "model_env": "GROQ_MODEL",
        "default_model": "openai/gpt-oss-120b",
        "base_attr": "GROQ_BASE_URL",
        "base_env": "GROQ_BASE_URL",
        "base_editable": False,
        "key_url": "https://console.groq.com/keys",
        "note": "Free tier and very fast. Every Groq model is on the free tier (with rate limits); paid plans just raise the limits.",
    },
    {
        "id": "openrouter",
        "label": "OpenRouter",
        "free": True,
        "key_attr": "OPENROUTER_API_KEY",
        "key_env": "OPENROUTER_API_KEY",
        "model_attr": "OPENROUTER_MODEL",
        "model_env": "OPENROUTER_MODEL",
        "default_model": "openai/gpt-4o-mini",
        "base_attr": "OPENROUTER_BASE_URL",
        "base_env": "OPENROUTER_BASE_URL",
        "base_editable": False,
        "key_url": "https://openrouter.ai/keys",
        "note": "One key, hundreds of models, some of them free. Paste any model id.",
    },
    {
        "id": "cerebras",
        "label": "Cerebras",
        "free": True,
        "key_attr": "CEREBRAS_API_KEY",
        "key_env": "CEREBRAS_API_KEY",
        "model_attr": "CEREBRAS_MODEL",
        "model_env": "CEREBRAS_MODEL",
        "default_model": "gpt-oss-120b",
        "base_attr": "CEREBRAS_BASE_URL",
        "base_env": "CEREBRAS_BASE_URL",
        "base_editable": False,
        "key_url": "https://cloud.cerebras.ai",
        "note": "Free tier and extremely fast. Rate-limited per minute and per day.",
    },
    {
        "id": "mistral",
        "label": "Mistral",
        "free": True,
        "key_attr": "MISTRAL_API_KEY",
        "key_env": "MISTRAL_API_KEY",
        "model_attr": "MISTRAL_MODEL",
        "model_env": "MISTRAL_MODEL",
        "default_model": "mistral-medium-latest",
        "base_attr": "MISTRAL_BASE_URL",
        "base_env": "MISTRAL_BASE_URL",
        "base_editable": False,
        "key_url": "https://console.mistral.ai/api-keys",
        "note": "Free Experiment plan covers most models (rate-limited); paid plans lift the limits.",
    },
    {
        "id": "xai",
        "label": "Grok (xAI)",
        "free": False,
        "key_attr": "XAI_API_KEY",
        "key_env": "XAI_API_KEY",
        "model_attr": "XAI_MODEL",
        "model_env": "XAI_MODEL",
        "default_model": "grok-4-fast",
        "base_attr": "XAI_BASE_URL",
        "base_env": "XAI_BASE_URL",
        "base_editable": False,
        "key_url": "https://console.x.ai",
        "note": "xAI's Grok models. Needs a paid API key.",
    },
    {
        "id": "together",
        "label": "Together AI",
        "free": False,
        "key_attr": "TOGETHER_API_KEY",
        "key_env": "TOGETHER_API_KEY",
        "model_attr": "TOGETHER_MODEL",
        "model_env": "TOGETHER_MODEL",
        "default_model": "meta-llama/Llama-3.3-70B-Instruct-Turbo",
        "base_attr": "TOGETHER_BASE_URL",
        "base_env": "TOGETHER_BASE_URL",
        "base_editable": False,
        "key_url": "https://api.together.ai/settings/api-keys",
        "note": "Open models (Llama, Qwen, DeepSeek), pay as you go. Some are free.",
    },
    {
        "id": "deepseek",
        "label": "DeepSeek",
        "free": False,
        "key_attr": "DEEPSEEK_API_KEY",
        "key_env": "DEEPSEEK_API_KEY",
        "model_attr": "DEEPSEEK_MODEL",
        "model_env": "DEEPSEEK_MODEL",
        "default_model": "deepseek-chat",
        "base_attr": "DEEPSEEK_BASE_URL",
        "base_env": "DEEPSEEK_BASE_URL",
        "base_editable": False,
        "key_url": "https://platform.deepseek.com/api_keys",
        "note": "Cheap and strong. Use deepseek-chat: the reasoning-only model can't drive tools.",
    },
    {
        "id": "anthropic",
        "label": "Claude",
        "free": False,
        "key_attr": "ANTHROPIC_API_KEY",
        "key_env": "ANTHROPIC_API_KEY",
        "model_attr": "ANTHROPIC_MODEL",
        "model_env": "ANTHROPIC_MODEL",
        "default_model": "claude-sonnet-5-5",
        "base_attr": None,
        "base_env": None,
        "base_editable": False,
        "key_url": "https://console.anthropic.com/settings/keys",
        "note": "Anthropic's Claude. Excellent at multi-step tasks. Needs a paid API key.",
    },
    {
        "id": "openai",
        "label": "OpenAI or compatible",
        "free": False,
        "key_attr": "OPENAI_API_KEY",
        "key_env": "OPENAI_API_KEY",
        "model_attr": "OPENAI_MODEL",
        "model_env": "OPENAI_MODEL",
        "default_model": "gpt-4o-mini",
        "base_attr": "OPENAI_BASE_URL",
        "base_env": "OPENAI_BASE_URL",
        "base_editable": True,
        "key_url": "https://platform.openai.com/api-keys",
        "note": "GPT models, or any OpenAI-compatible endpoint such as LM Studio (change the address).",
    },
    {
        "id": "ollama",
        "label": "Ollama (on this PC)",
        "free": True,
        "key_attr": None,
        "key_env": None,
        "model_attr": "OLLAMA_TEXT_MODEL",
        "model_env": "OLLAMA_TEXT_MODEL",
        "default_model": "qwen2.5:7b",
        "base_attr": "OLLAMA_HOST",
        "base_env": "OLLAMA_HOST",
        "base_editable": True,
        "key_url": "https://ollama.com/download",
        "note": "Fully private, no key and no quota. Needs a model with tool calling and, ideally, a GPU.",
    },
]
_BY_ID = {p["id"]: p for p in PROVIDERS}

_KEY_RE = re.compile(r"[A-Za-z0-9._\-]{8,400}")
_MODEL_RE = re.compile(r"[A-Za-z0-9._:/\-]{1,100}")
_BASE_RE = re.compile(r"https?://[^\s\"']{3,200}")


def is_done() -> bool:
    flag = memory.kv_get("setup_done")
    if flag is not None:
        return flag == "1"
    # Installs from before the wizard existed: a working key means they're set up already.
    return any(getattr(config, spec["key_attr"], "") for spec in PROVIDERS if spec["key_attr"])


# The brains the first-run wizard offers, free ones first. Everything else is under Settings > Brain.
WIZARD_BRAINS = ("groq", "gemini", "openrouter", "cerebras", "mistral", "anthropic", "openai", "deepseek")


def _keyed_brain() -> str:
    """The first brain in the failover order that has a key saved, else any brain with a key, else ""."""
    for pid in _active_order() + [p["id"] for p in PROVIDERS]:
        if _ready(pid):
            return pid
    return ""


def state() -> dict:
    pid = _keyed_brain()
    key = getattr(config, _BY_ID[pid]["key_attr"], "") if pid else ""
    return {
        "done": is_done(),
        "has_key": bool(key),
        "key_hint": f"...{key[-4:]}" if len(key) > 8 else "",
        "brain": pid,
        "brain_label": _BY_ID[pid]["label"] if pid else "",
        "brains": [
            {"id": b, "label": _BY_ID[b]["label"], "free": _BY_ID[b]["free"], "key_url": _BY_ID[b]["key_url"]}
            for b in WIZARD_BRAINS
            if b in _BY_ID
        ],
        "user_name": config.USER_NAME,
        "user_title": config.USER_TITLE,
        "city": config.HOME_CITY,
        "profile": user_profile.public(),
    }


def write_env(updates: dict[str, str], path=None) -> None:
    """Set KEY=value lines in the .env file, keeping every other line and comment as it was."""
    path = path or config.ENV_FILE
    updates = dict(updates)
    if path == config.ENV_FILE and keystore.enabled():
        # API keys go into the encrypted vault, never into .env as plain text.
        vaulted = [k for k in updates if keystore.is_secret(k)]
        for name in vaulted:
            keystore.put(name, str(updates.pop(name)).strip())
        # A stale plain-text copy left in .env would be moved back over the new key on the next start.
        for name in vaulted:
            updates[name] = None
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    remaining = dict(updates)
    out = []
    for line in lines:
        m = re.match(r"\s*([A-Z0-9_]+)\s*=", line)
        if m and m.group(1) in remaining and remaining[m.group(1)] is None:
            remaining.pop(m.group(1))
            out.append(f"# {m.group(1)} is stored encrypted in keys.vault (change it in Settings)")
        elif m and m.group(1) in remaining:
            out.append(f"{m.group(1)}={remaining.pop(m.group(1))}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in remaining.items() if v is not None]
    if not any(v is not None for v in updates.values()) and out == lines:
        return
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def test_gemini_key(key: str) -> tuple[bool, str]:
    key = key.strip()
    if not re.fullmatch(r"[\w.\-]{20,200}", key):
        return False, "That doesn't look like a Gemini API key. Copy it again from AI Studio."
    try:
        r = requests.get(
            "https://generativelanguage.googleapis.com/v1beta/models?pageSize=5",
            headers={"x-goog-api-key": key},
            timeout=12,
        )
    except requests.RequestException as e:
        return False, f"Couldn't reach Google to check the key ({type(e).__name__}). Check your internet."
    if r.status_code == 200:
        return True, "Key works."
    if r.status_code in (400, 401, 403):
        return False, "Google rejected that key. Copy it again from AI Studio."
    return False, f"Google answered {r.status_code}; try again in a minute."


def save(values: dict, brain=None) -> dict:
    """Apply wizard answers. Returns {"ok", "message", "state"}."""
    if values.get("brain_key"):
        # The wizard's "give me a brain" step: any provider, checked with a real call, then switched on first.
        pid = _canon(values.get("brain_provider") or "gemini")
        if pid not in _BY_ID or not _BY_ID[pid]["key_attr"]:
            return {"ok": False, "message": "Pick one of the listed brains.", "state": state()}
        order = [pid] + [p for p in _active_order() if p != pid]
        res = save_providers({"keys": {pid: str(values["brain_key"])}, "order": order}, brain)
        msg = f"Key works. I'm thinking with {_BY_ID[pid]['label']} now." if res["ok"] else res["message"]
        return {"ok": res["ok"], "message": msg, "state": state()}
    env_updates: dict[str, str] = {}
    if values.get("gemini_key"):
        ok, msg = test_gemini_key(str(values["gemini_key"]))
        if not ok:
            return {"ok": False, "message": msg, "state": state()}
    for field, (env_name, attr) in _ENV_KEYS.items():
        if field in values and values[field] is not None:
            v = str(values[field]).strip().replace("\n", " ")
            if field == "gemini_key" and not v:
                continue
            env_updates[env_name] = v
            setattr(config, attr, v)
            os.environ[env_name] = v
    if env_updates:
        write_env(env_updates)
        if "user_title" in values or "city" in values or "user_name" in values:
            from . import settings

            settings.update({k: str(values[k]) for k in ("user_title", "city", "user_name") if k in values})
    if values.get("gemini_key") and brain is not None:
        brain.reset()
    if isinstance(values.get("profile"), dict):
        user_profile.update(values["profile"])
    if values.get("done"):
        memory.kv_set("setup_done", "1")
    elif values.get("restart"):
        memory.kv_set("setup_done", "0")
    return {"ok": True, "message": "Saved.", "state": state()}


# ---------------------------------------------------------------- choosing a brain


def _canon(name: str) -> str:
    n = str(name).strip().lower()
    return providers._ALIASES.get(n, n)


def _active_order() -> list[str]:
    """The providers currently switched on, in failover order."""
    order: list[str] = []
    for raw in config.LLM_PROVIDERS:
        pid = _canon(raw)
        if pid in _BY_ID and pid not in order:
            order.append(pid)
    return order


def _ready(pid: str) -> bool:
    """An online brain with its key saved (Ollama and keyless brains may not be reachable, so they don't count)."""
    spec = _BY_ID.get(pid)
    return bool(spec and spec["key_attr"] and getattr(config, spec["key_attr"], ""))


def _first_unready(order: list[str]) -> int:
    """Where a newly keyed brain goes: after the brains that already work, before keyless ones and Ollama."""
    for i, pid in enumerate(order):
        if not _ready(pid):
            return i
    return len(order)


def _effective_order() -> list[str]:
    """The brains really in use: the switched-on ones plus every other keyed brain kept as a backup
    (providers.with_saved_keys). Settings shows exactly these as on, so a switch never lies."""
    try:
        names = providers.with_saved_keys(_active_order())
    except Exception:  # noqa: BLE001 - fall back to the plain list
        return _active_order()
    out: list[str] = []
    for n in names:
        pid = _canon(n)
        if pid in _BY_ID and pid not in out:
            out.append(pid)
    return out or _active_order()


def providers_state() -> dict:
    """What the Settings sheet shows. Never includes a full key, only the last four characters."""
    order = _effective_order()
    rows = []
    for spec in PROVIDERS:
        key = getattr(config, spec["key_attr"], "") if spec["key_attr"] else ""
        row = {
            "id": spec["id"],
            "label": spec["label"],
            "free": spec["free"],
            "needs_key": bool(spec["key_attr"]),
            "has_key": bool(key),
            "key_hint": f"...{key[-4:]}" if len(key) > 8 else "",
            "key_url": spec["key_url"],
            "note": spec["note"],
            "model": getattr(config, spec["model_attr"], "") or spec["default_model"],
            "default_model": spec["default_model"],
            "base": getattr(config, spec["base_attr"], "") if spec["base_attr"] else "",
            "base_editable": spec["base_editable"],
            "enabled": spec["id"] in order,
        }
        rows.append(row)
    rows.sort(key=lambda r: (0, order.index(r["id"])) if r["id"] in order else (1, 0))
    return {"providers": rows, "order": order}


def _get(url: str, headers: dict | None = None):
    try:
        return requests.get(url, headers=headers or {}, timeout=12), ""
    except requests.RequestException as e:
        return None, f"Couldn't reach {url.split('/')[2]} ({type(e).__name__}). Check your internet."


def _test_ollama(host: str, model: str) -> tuple[bool, str, list[str]]:
    host = host.rstrip("/")
    resp, err = _get(f"{host}/api/tags")
    if resp is None:
        return False, f"Ollama isn't answering at {host}. Install it from ollama.com and start it.", []
    if resp.status_code != 200:
        return False, f"Ollama answered {resp.status_code} at {host}.", []
    try:
        names = [m.get("name", "") for m in resp.json().get("models", []) if m.get("name")]
    except ValueError:
        return False, f"That address answered, but it doesn't look like Ollama ({host}).", []
    if not names:
        return False, f"Ollama is running but has no models yet. Run: ollama pull {model or 'qwen2.5:7b'}", []
    if model and model not in names and f"{model}:latest" not in names:
        return True, f"Ollama is running, but '{model}' isn't installed yet. Run: ollama pull {model}", names
    return True, f"Ollama is running ({len(names)} model{'s' if len(names) != 1 else ''} installed).", names


def test_provider(pid: str, key: str = "", model: str = "", base: str = "") -> tuple[bool, str, list[str]]:
    """Check a key (or a local server) against the service it belongs to.

    Returns (ok, message, models). `models` is only filled for Ollama, to fill the model dropdown.
    An empty key tests the key that is already saved. `check_provider` has the full answer.
    """
    r = check_provider(pid, key, model, base)
    return r["ok"], r["message"], r["installed"]


def _probe(pid: str, key: str, model: str, base: str) -> tuple[bool, str]:
    """Ask the chosen model for one tiny reply. A key can list models and still fail to chat (no credit on
    the account, or a model the key can't use), which is how a "working" key used to fail later.
    Returns (ok, problem). Anything unclear counts as ok: this only reports problems it is sure about."""
    if pid == "anthropic":
        url = f"{providers._ANTHROPIC_API}/messages"
        headers = {"x-api-key": key, "anthropic-version": providers._ANTHROPIC_VERSION}
        payload = {"model": model, "max_tokens": 1, "messages": [{"role": "user", "content": "Say OK"}]}
    else:
        url = f"{base}/chat/completions"
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        payload = {"model": model, "messages": [{"role": "user", "content": "Say OK"}]}
        if pid != "openai":  # newer OpenAI models reject max_tokens
            payload["max_tokens"] = 8
    try:
        r = requests.post(url, json=payload, headers=headers, timeout=20)
    except requests.RequestException:
        return True, ""
    text = getattr(r, "text", "") or ""
    if r.status_code == 402 or (r.status_code >= 400 and providers._NO_CREDIT.search(text)):
        return False, "credit"
    if r.status_code in (400, 404) and providers._MODEL_GONE.search(text):
        return False, "model"
    if r.status_code in (401, 403):
        return False, "key"
    return True, ""


def check_provider(pid: str, key: str = "", model: str = "", base: str = "") -> dict:
    """Test a provider and load the models it offers.

    Returns {"ok", "message", "installed" (Ollama names), "catalog": {"models", "live", "message"},
    "model": the model to use (the one asked for, or a working replacement when that one is gone)}.
    """
    out = {"ok": False, "message": "", "installed": [], "catalog": _suggested(pid), "model": model}

    def done(ok: bool, message: str) -> dict:
        out["ok"], out["message"] = ok, message
        return out

    spec = _BY_ID.get(pid)
    if not spec:
        return done(False, "I don't know that provider.")
    label = spec["label"]
    model = (model or getattr(config, spec["model_attr"], "") or spec["default_model"]).strip()
    out["model"] = model
    if pid == "ollama":
        ok, msg, names = _test_ollama(base or config.OLLAMA_HOST, model or config.OLLAMA_TEXT_MODEL)
        out["installed"] = names
        if names:
            out["catalog"] = _live(pid, model_catalog.parse(pid, {"models": [{"name": n} for n in names]}), label)
        return done(ok, msg)

    key = (key or "").strip() or getattr(config, spec["key_attr"], "")
    base = (base or (getattr(config, spec["base_attr"], "") if spec["base_attr"] else "")).rstrip("/")
    if pid == "gemini":
        ok, msg = test_gemini_key(key)
        if ok:
            rows = model_catalog.fetch(pid, key)
            if rows:
                out["catalog"] = _live(pid, rows, label)
        return done(ok, msg)

    local = pid == "openai" and ("localhost" in base or "127.0.0.1" in base)
    if not key and not local:
        return done(False, f"Paste your {label} key first.")
    if key and not _KEY_RE.fullmatch(key):
        return done(False, f"That doesn't look like a {label} key. Copy it again from the provider's page.")
    if base and not _BASE_RE.fullmatch(base):
        return done(False, "That address doesn't look right. It should start with http:// or https://.")

    rows: list[dict] = []
    if pid == "openrouter":
        # OpenRouter's /models is public, so it can't tell a bad key from a good one; /auth/key can.
        listed, _ = _get(f"{base}/models")
        if listed is not None and listed.status_code == 200:
            rows = _parse(pid, listed, base)
        resp, err = _get(f"{base}/auth/key", {"Authorization": f"Bearer {key}"})
    else:
        url, headers = model_catalog.list_request(pid, key, base)
        resp, err = _get(url, headers)
    if resp is None:
        return done(False, err)
    if resp.status_code in (401, 403):
        return done(False, f"{label} rejected that key. Copy it again from the provider's page.")
    if resp.status_code == 429:
        return done(True, f"{label} accepted the key but is rate-limiting right now.")
    if resp.status_code != 200:
        return done(False, f"{label} answered {resp.status_code}; try again in a minute.")
    if pid != "openrouter":
        rows = _parse(pid, resp, base)
    if rows:
        out["catalog"] = _live(pid, rows, label)

    note = ""
    if rows and not model_catalog.has(rows, model):
        swap = model_catalog.best(pid, rows)
        note = f" '{model}' isn't offered to this key any more, so I picked {swap}."
        model = out["model"] = swap
    ok, problem = _probe(pid, key, model, base)
    if not ok and problem == "credit":
        where = "console.anthropic.com > Billing" if pid == "anthropic" else "the provider's billing page"
        return done(False, f"{label} accepted the key, but the account has no credit for {model}. Add credit at {where}.")
    if not ok and problem == "model":
        swap = model_catalog.best(pid, [r for r in rows if r["id"] != model])
        if not swap:
            return done(False, f"{label} accepted the key but can't run '{model}'. Pick another model.")
        note = f" '{model}' isn't available, so I picked {swap}."
        model = out["model"] = swap
    if not ok and problem == "key":
        return done(False, f"{label} rejected that key. Copy it again from the provider's page.")
    for r in out["catalog"]["models"] if ok else []:
        if r["id"] == model:
            r["checked"] = True  # answered a real test message with this key
    return done(True, f"Key works with {model}.{note}" if model else "Key works.")


def _parse(pid: str, resp, base: str) -> list[dict]:
    try:
        return model_catalog.parse(pid, resp.json(), base)
    except ValueError:
        return []


def _live(pid: str, rows: list[dict], label: str) -> dict:
    free = sum(r["tier"] == model_catalog.FREE for r in rows)
    paid = len(rows) - free
    parts = [f"{free} free" if free else "", f"{paid} paid" if paid else ""]
    return {"models": rows, "live": True, "message": f"{' and '.join(p for p in parts if p)} models your key can use, live from {label}."}


def catalog(pid: str, key: str = "", base: str = "") -> dict:
    """The model picker's list for one provider: live when we can ask (a key is saved or given, the list is
    public, or the server is local), otherwise the suggested list."""
    spec = _BY_ID.get(pid)
    if not spec:
        return {"models": [], "live": False, "message": ""}
    key = (key or "").strip() or (getattr(config, spec["key_attr"], "") if spec["key_attr"] else "")
    base = (base or (getattr(config, spec["base_attr"], "") if spec["base_attr"] else "")).rstrip("/")
    can_ask = bool(key) or pid in ("ollama", "openrouter") or (pid == "openai" and ("localhost" in base or "127.0.0.1" in base))
    if can_ask and (not key or _KEY_RE.fullmatch(key)) and (not base or _BASE_RE.fullmatch(base)):
        rows = model_catalog.fetch(pid, key if spec["key_attr"] else "", base)
        if rows:
            return _live(pid, rows, spec["label"])
    return _suggested(pid)


def _suggested(pid: str) -> dict:
    hint = "Suggested models. Paste your key and press Test to load every model your key can use."
    if pid == "ollama":
        hint = "Suggested models. Start Ollama and press Test to list the ones installed on this PC."
    return {"models": list(model_catalog.SUGGESTED.get(pid, [])), "live": False, "message": hint}


def save_providers(values: dict, brain=None) -> dict:
    """Apply the Settings sheet's brain choices, live, without a restart.

    values: {"keys": {id: key}, "models": {id: model}, "bases": {id: url},
             "clear_keys": [id], "order": [id, ...]}
    Every new key is checked against its service first; if anything fails, nothing is saved.
    A blank key means "leave the saved key alone". `order` is the failover order and the on/off switch:
    a provider that is not listed is off. Without `order`, a provider that just got a key is added.
    """
    keys = dict(values.get("keys") or {})
    models = dict(values.get("models") or {})
    bases = dict(values.get("bases") or {})
    clear = [str(p) for p in (values.get("clear_keys") or [])]

    def fail(message: str, pid: str = "") -> dict:
        return {"ok": False, "message": message, "provider": pid, **providers_state()}

    for group in (keys, models, bases):
        for pid in group:
            if pid not in _BY_ID:
                return fail("I don't know that provider.", str(pid))
    for pid in clear:
        if pid not in _BY_ID:
            return fail("I don't know that provider.", pid)

    order_in = values.get("order")
    if order_in is not None:
        order: list[str] = []
        for raw in order_in:
            pid = _canon(raw)
            if pid not in _BY_ID:
                return fail(f"I don't know a provider called '{raw}'.")
            if pid not in order:
                order.append(pid)
        if not order:
            return fail("Keep at least one brain switched on.")
    else:
        order = _active_order()

    for pid, model in models.items():
        if model and not _MODEL_RE.fullmatch(str(model).strip()):
            return fail("That model name has characters I can't use.", pid)
    for pid, base in bases.items():
        if base and not _BASE_RE.fullmatch(str(base).strip()):
            return fail("That address doesn't look right. It should start with http:// or https://.", pid)

    # Check every new key against its provider before touching anything.
    swapped: list[str] = []
    for pid, key in keys.items():
        key = str(key).strip()
        if not key or not _BY_ID[pid]["key_attr"]:
            continue
        asked = str(models.get(pid, "")).strip()
        res = check_provider(pid, key, asked, str(bases.get(pid, "")).strip())
        if not res["ok"]:
            return fail(res["message"], pid)
        if res["model"] and res["model"] != asked and res["model"] != getattr(config, _BY_ID[pid]["model_attr"], ""):
            models[pid] = res["model"]  # the saved model was retired: use the working one the check picked
            swapped.append(f"{_BY_ID[pid]['label']} now uses {res['model']}")

    env_updates: dict[str, str] = {}

    def apply(env_name: str, attr: str, value: str) -> None:
        env_updates[env_name] = value
        setattr(config, attr, value)
        os.environ[env_name] = value

    # A brain that was in use and is now switched off stays off, even though its key is kept (otherwise the
    # automatic backups would bring it straight back and the switch would do nothing).
    off = [p for p in (getattr(config, "LLM_OFF", []) or []) if p in _BY_ID]
    if order_in is not None:
        for pid in _effective_order():
            if pid not in order and pid not in off:
                off.append(pid)
    off = [p for p in off if p not in order and not str(keys.get(p, "")).strip()]
    if off != list(getattr(config, "LLM_OFF", []) or []):
        config.LLM_OFF = off
        env_updates["LLM_OFF"] = ",".join(off)
        os.environ["LLM_OFF"] = env_updates["LLM_OFF"]

    turned_on: list[str] = []
    for pid, key in keys.items():
        spec = _BY_ID[pid]
        key = str(key).strip()
        if key and spec["key_attr"]:
            apply(spec["key_env"], spec["key_attr"], key)
            if pid not in order:
                # Pasting a key that works means "use it". Leaving its switch off used to save the key and then
                # keep asking for Ollama, which is what a fresh PC with only a Groq key ran into.
                order.insert(_first_unready(order), pid)
                turned_on.append(spec["label"])
    for pid in clear:
        spec = _BY_ID[pid]
        if spec["key_attr"]:
            apply(spec["key_env"], spec["key_attr"], "")
    for pid, model in models.items():
        model = str(model).strip()
        if model:
            apply(_BY_ID[pid]["model_env"], _BY_ID[pid]["model_attr"], model)
    for pid, base in bases.items():
        spec = _BY_ID[pid]
        base = str(base).strip().rstrip("/")
        if base and spec["base_attr"] and spec["base_editable"]:
            apply(spec["base_env"], spec["base_attr"], base)

    config.LLM_PROVIDERS = list(order)
    env_updates["LLM_PROVIDERS"] = ",".join(order)
    os.environ["LLM_PROVIDERS"] = env_updates["LLM_PROVIDERS"]
    write_env(env_updates)

    if brain is not None:
        brain.providers = providers._build(order) or brain.providers
        brain.reset()

    message = "Saved."
    if turned_on:
        message += f" Switched on {', '.join(turned_on)}, so I'm using it now."
    if swapped:
        message += " " + "; ".join(swapped) + "."
    keyless = [
        _BY_ID[p]["label"] for p in order if _BY_ID[p]["key_attr"] and not getattr(config, _BY_ID[p]["key_attr"], "")
    ]
    if keyless:
        message += f" {', '.join(keyless)} still needs a key, so I'll skip it until you add one."
    return {"ok": True, "message": message, **providers_state()}
