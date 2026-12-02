"""Local rate-limit spacing, daily quota caps, and HTTP backoff for free-tier APIs."""

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import random
import sys
import time
from zoneinfo import ZoneInfo

from filelock import FileLock
import requests

from src.core.local_secrets import secret
from src.core.paths import STATE_DIR as _DEFAULT_STATE_DIR

STATE_DIR = _DEFAULT_STATE_DIR
QUOTA_FILE = STATE_DIR / "quota_usage.json"
QUOTA_LOCK = STATE_DIR / "quota_usage.lock"

PROVIDER_LIMITS = {
    "gemini-3.1-flash-lite": {"min_interval": 4.5, "daily_cap": 450, "warn_at": 400},
    "gemini-3.5-flash-lite": {"min_interval": 4.5, "daily_cap": 450, "warn_at": 400},
    "gemini-4-hydrogen": {"min_interval": 13.0, "daily_cap": 18, "warn_at": 15},
    "gemini-3.8-flash": {"min_interval": 13.0, "daily_cap": 18, "warn_at": 15},
    "gemini-3.6-flash": {"min_interval": 13.0, "daily_cap": 18, "warn_at": 15},
    "pixabay": {"min_interval": 0.7, "daily_cap": None, "warn_at": None},
    "coverr": {"min_interval": 0.5, "daily_cap": None, "warn_at": None, "hourly_cap": 50},
    "cloudflare_flux": {"min_interval": 0.5, "daily_cap": 24, "warn_at": None},
    "internet_archive": {"min_interval": 1.0, "daily_cap": None, "warn_at": None},
    "pexels": {"min_interval": 0.5, "daily_cap": None, "warn_at": None},
    "wikimedia": {"min_interval": 0.5, "daily_cap": None, "warn_at": None},
    "nasa": {"min_interval": 0.5, "daily_cap": None, "warn_at": None},
    "loc": {"min_interval": 0.5, "daily_cap": None, "warn_at": None},
    "youtube_comments": {"min_interval": .35, "daily_cap": 30, "warn_at": 24},
    "instagram_comments": {"min_interval": .5, "daily_cap": 30, "warn_at": 24},
}

# Project ceilings, not a statement of the quotas assigned to Google accounts.
MODEL_POOLS = {
    "embed": ("gemini-embedding-2", "gemini-embedding-001"),
    "decide": ("gemini-decision-1",),
    "workhorse": ("gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-2.5-flash-lite"),
    "code_3d": ("gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3-flash-preview", "gemini-2.5-flash"),
    "patch_small": ("gemma-4-31b-it", "gemma-4-26b-a4b-it"),
    "music": ("lyria-realtime-exp",),
}
MODEL_BUDGETS = {
    "gemini-embedding-2": (100, 30000, 1000, .6), "gemini-embedding-001": (100, 30000, 1000, .6),
    "gemini-decision-1": (200, 50000, 10000, .3),
    "gemini-3.1-flash-lite": (15, 250000, 500, 4.5), "gemini-3.5-flash-lite": (15, 250000, 500, 4.5),
    "gemini-2.5-flash-lite": (10, 250000, 20, 7),
    "gemini-4-hydrogen": (5, 250000, 20, 14), "gemini-3.8-flash": (5, 250000, 20, 14),
    "gemini-3.6-flash": (5, 250000, 20, 14), "gemini-3-flash-preview": (5, 250000, 20, 14),
    "gemini-2.5-flash": (5, 250000, 20, 14),
    "gemma-4-31b-it": (30, 16000, 14400, 2.5), "gemma-4-26b-a4b-it": (30, 16000, 14400, 2.5),
    "lyria-realtime-exp": (15, 16000, 1500, 4.5),
}
MODEL_BLACKLIST = frozenset({
    "genie-4", "gemini-4-neon", "gemini-4-carbon", "gemini-4-argon", "gemini-omni-1.2-flash",
    "gemini-nano-banana-2.1", "nano-banana-2", "gemini-3.1-pro", "gemini-2.5-pro", "gemini-2.5-pro-tts",
    "gemini-2-flash", "gemini-2-flash-lite", "deep-research-pro-preview", "lyria-3-clip", "computer-use-preview",
})


def check_model(model):
    if model and model.casefold().removeprefix("models/") in MODEL_BLACKLIST:
        raise ValueError(f"Model {model} is disabled by the free-only router.")


def reserve_model(model, tokens, *, path=None, clock=time.time, sleep=time.sleep):
    """Reserve an attempt transactionally, including concurrent workers on the same SQLite store."""
    from src.analytics.analytics_store import open_store

    check_model(model)
    rpm, tpm, rpd, spacing = MODEL_BUDGETS[model]
    limit = int(tpm * .75)
    if tokens > limit:
        return False
    deadline = clock() + 65
    while clock() <= deadline:
        now = clock()
        date = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        with open_store(path) as db:
            db.execute("BEGIN IMMEDIATE")
            daily = db.execute("SELECT calls_used FROM api_usage WHERE utc_date=? AND model_id=?",
                               (date, model)).fetchone()
            if daily and daily[0] >= int(rpd * .8):
                return False
            db.execute("DELETE FROM api_usage_events WHERE started_at<=?", (now - 60,))
            events = db.execute("SELECT started_at,tokens_est FROM api_usage_events WHERE model_id=? ORDER BY started_at",
                                (model,)).fetchall()
            delay = max(0, events[-1][0] + spacing - now) if events else 0
            if events and (len(events) >= rpm or sum(event[1] for event in events) + tokens > limit):
                delay = max(delay, events[0][0] + 60 - now)
            if delay <= 0:
                db.execute("""INSERT INTO api_usage VALUES (?, ?, 1, ?)
                    ON CONFLICT(utc_date,model_id) DO UPDATE SET calls_used=calls_used+1,tokens_est=tokens_est+excluded.tokens_est""",
                           (date, model, tokens))
                db.execute("INSERT INTO api_usage_events VALUES (?,?,?)", (model, now, tokens))
                return True
        sleep(min(delay + .02, 60))
    return False


def _openai_compat_fallback(payload, timeout):
    """Try optional free OpenAI-compatible backup coding endpoints when Gemini code_3d pools fail."""
    parts = [part.get("text", "") for entry in payload.get("contents", ())
             for part in entry.get("parts", ()) if isinstance(part, dict) and part.get("text")]
    prompt = "\n".join(parts).strip()
    if not prompt:
        return None
    backups = (
        ("zai", "https://api.z.ai/api/paas/v4/chat/completions",
         secret("ZAI_API_KEY").strip(), secret("ZAI_MODEL").strip() or "glm-4.7-flash"),
        ("openrouter", "https://openrouter.ai/api/v1/chat/completions",
         secret("OPENROUTER_API_KEY").strip(), secret("OPENROUTER_FREE_MODEL").strip() or "qwen/qwen3-coder:free"),
    )
    want_json = payload.get("generationConfig", {}).get("responseMimeType") == "application/json"
    for provider, url, key, backup_model in backups:
        if not key:
            continue
        body = {"model": backup_model, "messages": [{"role": "user", "content": prompt}], "temperature": 0.2}
        if want_json:
            body["response_format"] = {"type": "json_object"}
        try:
            response = requests.post(url, headers={"Authorization": f"Bearer {key}"}, json=body, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError):
            continue
        if not response.ok:
            continue
        try:
            text = response.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        wrapped = requests.Response()
        wrapped.status_code = 200
        wrapped._content = json.dumps({"candidates": [{"content": {"parts": [{"text": text}]}}]}).encode("utf-8")
        return wrapped, f"{provider}:{backup_model}"
    return None


def call_model(role, api_key, payload, *, model=None, timeout=40):
    """Make a guarded request through a documented, allowlisted REST endpoint."""
    check_model(model)
    pool = MODEL_POOLS[role]
    if model and model not in pool:
        raise ValueError("Model is outside the requested pool.")
    if role == "music":
        raise ValueError("Lyria RealTime requires the streaming transport.")
    last = None
    encoded = json.dumps(payload, ensure_ascii=False)
    estimated = max(1, (len(encoded.encode()) + 2) // 3)
    # Inline JPEGs tokenize by image, not by base64 length.
    def image_cost(value):
        if isinstance(value, dict):
            return sum((len(item) - 1024) // 3 if key == "data" and isinstance(item, str)
                       and (value.get("type") == "image" or "mimeType" in value or "mime_type" in value)
                       and len(item) > 1024 else image_cost(item) for key, item in value.items())
        return sum(map(image_cost, value)) if isinstance(value, list) else 0
    estimated = max(1, estimated - image_cost(payload))
    if role == "patch_small" and estimated >= 3500:
        raise ValueError("Patch prompts must be under 3,500 estimated tokens.")
    base = "https://generativelanguage.googleapis.com/v1beta"
    for candidate in (model,) if model else pool:
        if not reserve_model(candidate, estimated):
            continue
        data = dict(payload)
        if role == "decide":
            data["model"] = candidate
            url = f"{base}/decisions"
        elif role == "embed":
            if isinstance(data.get("requests"), list):
                data["requests"] = [dict(item, model=f"models/{candidate}") for item in data["requests"]]
                url = f"{base}/models/{candidate}:batchEmbedContents"
            else:
                data["model"] = f"models/{candidate}"
                url = f"{base}/models/{candidate}:embedContent"
        else:
            url = gemini_endpoint(candidate)
        try:
            response = requests.post(url, headers={"x-goog-api-key": api_key}, json=data, timeout=timeout)
        except (requests.Timeout, requests.ConnectionError):
            continue
        last = response, candidate
        if response.status_code not in (403, 404, 429, 500, 502, 503, 504):
            return last
    if role == "code_3d" and not model:
        if backup := _openai_compat_fallback(payload, timeout):
            return backup
    if last:
        return last
    raise ValueError(f"No available model in the {role} pool.")


def model_usage():
    from src.analytics.analytics_store import open_store

    day = datetime.now(timezone.utc).date().isoformat()
    with open_store() as db:
        return [dict(row) for row in db.execute(
            "SELECT model_id,calls_used,tokens_est FROM api_usage WHERE utc_date=? ORDER BY model_id", (day,))]


def _today():
    return datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()


def _load_state(today):
    data = None
    if os.environ.get("SHORTS_HOSTED_QUOTA") == "sqlite":
        from src.analytics.analytics_store import open_store

        with open_store() as db:
            db.execute("CREATE TABLE IF NOT EXISTS quota_state (id INTEGER PRIMARY KEY, data TEXT NOT NULL)")
            row = db.execute("SELECT data FROM quota_state WHERE id=1").fetchone()
            if row:
                data = json.loads(row["data"])
    elif QUOTA_FILE.is_file():
        try:
            data = json.loads(QUOTA_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    if isinstance(data, dict):
        counts = data.get("counts", {}) if data.get("date") == today else {}
        last_called = data.get("last_called", {})
        if isinstance(counts, dict) and isinstance(last_called, dict):
            return {"date": today, "counts": counts, "last_called": last_called,
                    "coverr_hour": data.get("coverr_hour", []), "flux": data.get("flux", {})}
    return {"date": today, "counts": {}, "last_called": {}}


def _save_state(data):
    if os.environ.get("SHORTS_HOSTED_QUOTA") == "sqlite":
        from src.analytics.analytics_store import open_store

        with open_store() as db:
            db.execute("INSERT OR REPLACE INTO quota_state VALUES (1, ?)", (json.dumps(data),))
        return
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    temporary = QUOTA_FILE.with_suffix(".tmp")
    temporary.write_text(json.dumps(data, indent=2), encoding="utf-8")
    temporary.replace(QUOTA_FILE)


def quota_status():
    """Return a snapshot of today's tracked provider request counts."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with FileLock(QUOTA_LOCK, timeout=30):
        return _load_state(_today())


def reserve_slot(provider_id, *, fallback_provider=None):
    """Reserve a rate-limited request slot, falling back or raising at daily RPD caps."""
    if provider_id not in PROVIDER_LIMITS:
        raise ValueError(f"Unsupported rate-limited provider: {provider_id}")
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    wait_seconds = 0.0
    active = provider_id
    with FileLock(QUOTA_LOCK, timeout=30):
        state = _load_state(_today())
        limits = PROVIDER_LIMITS[active]
        flux_day = datetime.now(ZoneInfo("UTC")).date().isoformat()
        if active == "cloudflare_flux":
            flux = state.get("flux", {})
            count = int(flux.get("count", 0)) if flux.get("date") == flux_day else 0
        else:
            count = int(state["counts"].get(active, 0))
        if limits["daily_cap"] is not None and count >= limits["daily_cap"]:
            if fallback_provider and fallback_provider in PROVIDER_LIMITS:
                print(
                    f"Rate guard: {active} reached its daily cap ({count}/{limits['daily_cap']}); "
                    f"falling back to {fallback_provider}.",
                    file=sys.stderr,
                )
                active = fallback_provider
                limits = PROVIDER_LIMITS[active]
                count = int(state["counts"].get(active, 0))
            else:
                raise ValueError(f"Daily quota cap reached for {active} ({count}/{limits['daily_cap']}).")
        if limits["daily_cap"] is not None and count >= limits["daily_cap"]:
            raise ValueError(f"Daily quota cap reached for {active} ({count}/{limits['daily_cap']}).")
        if limits["warn_at"] is not None and count + 1 >= limits["warn_at"]:
            print(
                f"Rate guard warning: {active} request {count + 1}/{limits['daily_cap']} for today.",
                file=sys.stderr,
            )
        now = time.time()
        last = float(state["last_called"].get(active, 0.0) or 0.0)
        if last > now + 5:
            last = now
        target = max(now, last + limits["min_interval"])
        if "hourly_cap" in limits:
            recent = [stamp for stamp in state.get("coverr_hour", []) if stamp > target - 3600]
            if len(recent) >= limits["hourly_cap"]:
                raise ValueError(f"Hourly quota cap reached for {active}.")
            state["coverr_hour"] = [*recent, target]
        wait_seconds = max(0.0, target - now)
        state["last_called"][active] = target
        state["counts"][active] = count + 1
        if active == "cloudflare_flux":
            state["flux"] = {"date": flux_day, "count": count + 1}
        _save_state(state)
    if wait_seconds > 0:
        time.sleep(wait_seconds)
    return active


def request_with_backoff(method, url, *, provider_id, fallback_provider=None, fallback_url=None,
                         fallback_timeout=None, max_retries=3, **kwargs):
    """Send an HTTP request under rate-limit spacing with exponential backoff and fallback on 429/503/timeouts."""
    active = reserve_slot(provider_id, fallback_provider=fallback_provider)
    target_url = fallback_url if (active != provider_id and fallback_url) else url
    sender = {"GET": requests.get, "POST": requests.post}.get(method.upper())
    response = None
    for attempt in range(max_retries + 1):
        options = dict(kwargs, timeout=fallback_timeout) if active != provider_id and fallback_timeout else kwargs
        try:
            response = sender(target_url, **options) if sender else requests.request(method, target_url, **options)
        except (requests.Timeout, requests.ConnectionError) as error:
            if attempt == max_retries:
                raise
            delay = min(15.0, (2 ** attempt) * 1.5 + random.uniform(0.2, 0.6))
            next_provider = (
                fallback_provider
                if fallback_provider and fallback_provider != active and fallback_url
                else active
            )
            print(
                f"{active} raised {type(error).__name__}; "
                + (f"falling back to {next_provider} " if next_provider != active else "")
                + f"retrying in {delay:.1f}s ({attempt + 1}/{max_retries}).",
                file=sys.stderr,
            )
            time.sleep(delay)
            active = reserve_slot(
                next_provider,
                fallback_provider=fallback_provider if next_provider != fallback_provider else None,
            )
            if active != provider_id and fallback_url:
                target_url = fallback_url
            continue
        if response.status_code not in (429, 503) or attempt == max_retries:
            return response, active
        if fallback_provider and active != fallback_provider and fallback_url:
            print(f"{active} returned HTTP {response.status_code}; switching to {fallback_provider}.",
                  file=sys.stderr, flush=True)
            active = reserve_slot(fallback_provider)
            target_url = fallback_url
            continue
        retry_after = response.headers.get("Retry-After", "").strip()
        try:
            delay = min(60.0, max(1.0, float(retry_after))) if retry_after else None
        except ValueError:
            delay = None
        if delay is None:
            delay = min(60.0, (2 ** attempt) * 2.0 + random.uniform(0.2, 0.8))
        print(
            f"{active} returned HTTP {response.status_code}; retrying in {delay:.1f}s "
            f"({attempt + 1}/{max_retries}).",
            file=sys.stderr,
        )
        time.sleep(delay)
        active = reserve_slot(active, fallback_provider=fallback_provider if active != fallback_provider else None)
        if active != provider_id and fallback_url:
            target_url = fallback_url
    return response, active


def gemini_endpoint(model):
    check_model(model)
    return f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


def call_gemini(api_key, payload, *, model="gemini-3.1-flash-lite", fallback_model=None, timeout=40):
    """Send one rate-limited Gemini generateContent call, returning (response, active_model)."""
    fallback_url = gemini_endpoint(fallback_model) if fallback_model else None
    return request_with_backoff(
        "POST",
        gemini_endpoint(model),
        provider_id=model,
        fallback_provider=fallback_model,
        fallback_url=fallback_url,
        fallback_timeout=(8, min(timeout, 35)) if fallback_url else None,
        headers={"x-goog-api-key": api_key},
        json=payload,
        timeout=timeout,
    )
