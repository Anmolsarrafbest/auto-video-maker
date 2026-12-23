"""Local rate-limit spacing, daily quota caps, and HTTP backoff for free-tier APIs."""

from collections import Counter
from contextlib import contextmanager
from contextvars import ContextVar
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
from urllib3.util import Timeout as HttpTimeout

from src.core.gemini_models import (DISCOVERY_LITE_MODELS, FLASH_36, FLASH_38, FLASH_LITE, FLASH_LITE_ALTERNATE, HELIUM,
                                    HYDROGEN, MODEL_BLACKLIST, MODEL_BUDGETS, MODEL_POOLS)
from src.core.local_secrets import secret
from src.core.paths import STATE_DIR as _DEFAULT_STATE_DIR

STATE_DIR = _DEFAULT_STATE_DIR
QUOTA_FILE = STATE_DIR / "quota_usage.json"
QUOTA_LOCK = STATE_DIR / "quota_usage.lock"
DISCOVERY_BUDGET = ContextVar("discovery_gemini_budget", default=None)
FAILOVER_STATUS = (403, 404, 429, 500, 502, 503, 504)
DISCOVERY_LITE_STAGES = {"topic", "beats", "beat0_repair"}

PROVIDER_LIMITS = {
    FLASH_LITE: {"min_interval": 4.5, "daily_cap": 450, "warn_at": 400},
    FLASH_LITE_ALTERNATE: {"min_interval": 4.5, "daily_cap": 450, "warn_at": 400},
    HELIUM: {"min_interval": 13.0, "daily_cap": 18, "warn_at": 15},
    HYDROGEN: {"min_interval": 13.0, "daily_cap": 18, "warn_at": 15},
    FLASH_38: {"min_interval": 13.0, "daily_cap": 18, "warn_at": 15},
    FLASH_36: {"min_interval": 13.0, "daily_cap": 18, "warn_at": 15},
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

def check_model(model):
    if model and model.casefold().removeprefix("models/") in MODEL_BLACKLIST:
        raise ValueError(f"Model {model} is disabled by the free-only router.")


def reserve_model(model, tokens, *, path=None, clock=time.time, sleep=time.sleep, stage="other", wait_seconds=65):
    """Reserve an attempt transactionally, including concurrent workers on the same SQLite store."""
    from src.analytics.analytics_store import open_store

    check_model(model)
    if model not in MODEL_BUDGETS:
        raise ValueError(f"No configured quota for model {model}.")
    rpm, tpm, rpd, spacing = MODEL_BUDGETS[model]
    limit = int(tpm * .75)
    if tokens > limit:
        return False
    deadline = clock() + wait_seconds
    while clock() <= deadline:
        now = clock()
        date = datetime.fromtimestamp(now, timezone.utc).date().isoformat()
        with open_store(path, timeout=min(20, max(0, deadline - now))) as db:
            db.execute("BEGIN IMMEDIATE")
            daily = db.execute("SELECT COALESCE(SUM(calls_used), 0) FROM api_usage WHERE utc_date=? AND model_id=?",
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
                if clock() > deadline:
                    return False
                db.execute("""INSERT INTO api_usage (utc_date, model_id, stage, calls_used, tokens_est) VALUES (?, ?, ?, 1, ?)
                    ON CONFLICT(utc_date,model_id,stage) DO UPDATE SET calls_used=calls_used+1,tokens_est=tokens_est+excluded.tokens_est""",
                           (date, model, stage, tokens))
                db.execute("INSERT INTO api_usage_events VALUES (?,?,?)", (model, now, tokens))
                return True
        remaining = deadline - clock()
        if delay + .02 >= remaining:
            return False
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


class DiscoveryGeminiBudget:
    """Limit retries, time and failing Gemini models within a discovery batch."""

    def __init__(self, *, clock=time.monotonic, sleep=time.sleep):
        self.clock = clock
        self.sleep = sleep
        self.failures = Counter()
        self.calls = Counter()
        self.cooldown = {}

    def usage(self):
        return [{"stage": stage, "model_id": model, "calls_used": count}
                for (stage, model), count in sorted(self.calls.items())]

    def request(self, stage, pool, send, tokens, *, timeout):
        start = self.clock()
        high_tier_narration = any(model in pool for model in (HELIUM, HYDROGEN)) and stage in ("script", "revise")
        deadline = start + (360 if high_tier_narration else 90)
        last = None
        attempt = 0
        backoff = 0
        for model in pool:
            max_failures = 1 if (model in (HELIUM, HYDROGEN) and len(pool) > 2) else 2
            model_failures = 0
            if len(pool) > 2:
                backoff = 0
            while self.failures[model] < max_failures and self.clock() >= self.cooldown.get(model, 0):
                remaining = deadline - self.clock()
                if remaining <= backoff + 1:
                    break
                if backoff:
                    self.sleep(backoff)
                    backoff = 0
                if not reserve_model(model, tokens, stage=stage, wait_seconds=min(65, deadline - self.clock() - 1),
                                     sleep=self.sleep):
                    break
                remaining = deadline - self.clock()
                if remaining <= 0:
                    break
                attempt += 1
                self.calls[stage, model] += 1
                tag = f"[{stage}] model={model} attempt={attempt}"
                print(f"{tag} elapsed_seconds={self.clock() - start:.2f} request", flush=True)
                try:
                    read_timeout = 120 if high_tier_narration and model in (HELIUM, HYDROGEN) else min(timeout, 22)
                    response = send(model, HttpTimeout(total=remaining, connect=4, read=read_timeout))
                except (requests.Timeout, requests.ConnectionError) as error:
                    outcome = type(error).__name__
                    status = None
                else:
                    status = response.status_code
                    outcome = f"HTTP {status}"
                    last = response, model
                print(f"{tag} elapsed_seconds={self.clock() - start:.2f} response={outcome}", flush=True)
                if status is not None and status < 400:
                    return last
                self.failures[model] += 1
                model_failures += 1
                if self.failures[model] == max_failures:
                    print(f"[{stage}] {model} paused for the rest of the discovery batch.", flush=True)
                if status is not None and status not in FAILOVER_STATUS:
                    return last
                if status in (403, 404, 429):
                    if status == 429:
                        try:
                            delay = max(0, float(response.headers.get("Retry-After", "60")))
                        except (TypeError, ValueError):
                            delay = 60
                        self.cooldown[model] = self.clock() + delay
                    break
                backoff = (5, 15)[min(model_failures - 1, 1)]
        return last


@contextmanager
def discovery_gemini_batch():
    budget = DiscoveryGeminiBudget()
    token = DISCOVERY_BUDGET.set(budget)
    try:
        yield budget
    finally:
        DISCOVERY_BUDGET.reset(token)


def call_model(role, api_key, payload, *, model=None, timeout=40, stage=None):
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

    def send(candidate, request_timeout):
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
        return requests.post(url, headers={"x-goog-api-key": api_key}, json=data, timeout=request_timeout)

    candidates = (model,) if model else pool
    batch = DISCOVERY_BUDGET.get()
    if stage is not None or batch is not None:
        batch = batch or DiscoveryGeminiBudget()
        if stage in DISCOVERY_LITE_STAGES or (role == "code_3d" and not model):
            candidates = DISCOVERY_LITE_MODELS
        if stage not in ("script", "revise"):
            candidates = tuple(candidate for candidate in candidates if MODEL_BUDGETS[candidate][2] > 20)
        result = batch.request(stage or role, candidates, send, estimated, timeout=timeout)
        if result is not None and result[0].ok:
            return result
        if role == "code_3d" and not model:
            if backup := _openai_compat_fallback(payload, timeout):
                return backup
        if result is not None:
            return result
        raise ValueError(f"No model available within the {stage or role} time or quota budget.")

    for candidate in candidates:
        retry_delays = ()
        if role == "script_default":
            retry_delays = (30, 60, 120, 180)
        elif role in ("script", "code_3d") and candidate == HYDROGEN:
            retry_delays = (30, 45, 60, 90)
        max_attempts = len(retry_delays) + 1
        for attempt in range(max_attempts):
            if not reserve_model(candidate, estimated):
                break
            retry_after = ""
            try:
                response = send(candidate, timeout)
            except (requests.Timeout, requests.ConnectionError) as error:
                reason = type(error).__name__
                status = None
            else:
                status = response.status_code
                last = response, candidate
                if status not in FAILOVER_STATUS:
                    return last
                reason = f"HTTP {status}"
                if attempt + 1 < max_attempts:
                    retry_after = response.headers.get("Retry-After", "")
            if role in ("script", "script_default", "script_narration"):
                print(f"Script model {candidate} failed ({reason}).", flush=True)
            if attempt + 1 == max_attempts or status in (403, 404):
                break
            delay = max(60 if status == 429 else 0, retry_delays[attempt])
            try:
                delay = max(delay, float(retry_after))
            except (TypeError, ValueError):
                pass
            if delay > (300 if role in ("script_default", "script_narration") else 120):
                print(f"{candidate} requested a {delay:g}s cooldown beyond this retry window.", flush=True)
                break
            print(f"{candidate}: waiting {delay:g}s before attempt {attempt + 2}/{max_attempts}.", flush=True)
            time.sleep(delay)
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
            "SELECT stage,model_id,calls_used,tokens_est FROM api_usage WHERE utc_date=? ORDER BY stage,model_id", (day,))]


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
    """Space HTTP requests and switch models on unavailable endpoints, overload or timeouts."""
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
        can_fallback = fallback_provider and active != fallback_provider and fallback_url
        if (attempt == max_retries or response.status_code not in (404, 429, 503)
                or (response.status_code == 404 and not can_fallback)):
            return response, active
        if can_fallback:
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


def call_gemini(api_key, payload, *, model=FLASH_LITE, fallback_model=None, timeout=40):
    """Send one rate-limited Gemini generateContent call, returning (response, active_model)."""
    if DISCOVERY_BUDGET.get() is not None and model in DISCOVERY_LITE_MODELS:
        return call_model("discovery_lite", api_key, payload, timeout=timeout, stage="visual_relevance")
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
