"""Muse Ember client with a hard budget guard and a full call trace.

Every real call goes through Budget.reserve() first. If the worst-case cost of
the call would push total spend past the limit, the call is refused.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Read KEY=VALUE lines from .env (gitignored). Real env vars win."""
    if not path.exists() or os.environ.get("GPUPROOF_NO_DOTENV"):
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


_load_dotenv(ROOT / ".env")
TRACE_DIR = Path(os.environ.get("GPUPROOF_TRACE_DIR", ROOT / "traces"))

BASE_URL = os.environ.get("MODEL_BASE_URL", "https://api.meta.ai/v1")
MODEL_ID = os.environ.get("MODEL_ID", "muse-ember-1.0")

# USD per 1M tokens: (input, cached input, output). Only Ember's price is known
# (spec section 7). Another model is refused until its price is added here or
# given as MODEL_PRICE="in,cached,out", so the budget guard is never guessing.
PRICES = {"muse-ember-1.0": (0.10, 0.004, 0.50)}
if os.environ.get("MODEL_PRICE"):
    PRICES[MODEL_ID] = tuple(float(x) for x in os.environ["MODEL_PRICE"].split(","))
if MODEL_ID not in PRICES:
    raise SystemExit(f"No price known for model {MODEL_ID!r}. Set MODEL_PRICE=in,cached,out "
                     "(USD per 1M tokens) from the Meta pricing page before using it.")
PRICE_IN, PRICE_CACHED, PRICE_OUT = PRICES[MODEL_ID]
MAX_INPUT_TOKENS = 200_000  # above this the whole request is billed higher


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


def usage_cost(prompt_tokens: int, completion_tokens: int, cached_tokens: int = 0,
               prices: tuple | None = None) -> float:
    p_in, p_cached, p_out = prices or (PRICE_IN, PRICE_CACHED, PRICE_OUT)
    fresh = max(prompt_tokens - cached_tokens, 0)
    return (fresh * p_in + cached_tokens * p_cached + completion_tokens * p_out) / 1e6


def estimate_input_tokens(*texts) -> int:
    # characters / 3 is pessimistic on purpose. A user message may be a list of content parts
    # (text, image_url, file); images are billed by size, so each counts as a pessimistic 3,000
    # tokens, and a PDF as 3,000 per started 100 KB.
    n = 16
    for t in texts:
        if isinstance(t, list):
            for part in t:
                if part.get("type") == "text":
                    n += len(part["text"]) // 3
                elif part.get("type") == "image_url":
                    n += 3000
                elif part.get("type") == "file":
                    n += 3000 * (1 + len(part["file"].get("file_data", "")) * 3 // 4 // 100_000)
        else:
            n += len(t) // 3
    return n


def trace_safe(user):
    """Media parts are replaced by a short note in the trace (size and type), so the trace stays readable."""
    if not isinstance(user, list):
        return user
    out = []
    for part in user:
        if part.get("type") == "text":
            out.append(part["text"])
        elif part.get("type") == "image_url":
            url = part["image_url"]["url"]
            out.append(f"[image {url.split(';')[0].removeprefix('data:')}, {len(url) * 3 // 4 // 1024} KB]")
        elif part.get("type") == "file":
            f = part["file"]
            out.append(f"[file {f.get('filename')}, {len(f.get('file_data', '')) * 3 // 4 // 1024} KB]")
    return "\n".join(out)


def parse_wait(text: str, retry_after: str | None) -> float | None:
    """Seconds to wait from 'try again in 1h2m3.5s' style text, else the Retry-After header."""
    m = re.search(r"try again in ((?:\d+h)?(?:\d+m)?(?:[\d.]+s)?)", text or "")
    if m and m.group(1):
        h = re.search(r"(\d+)h", m.group(1)); mi = re.search(r"(\d+)m(?!s)", m.group(1)); se = re.search(r"([\d.]+)s", m.group(1))
        total = (int(h.group(1)) * 3600 if h else 0) + (int(mi.group(1)) * 60 if mi else 0) + (float(se.group(1)) if se else 0)
        if total:
            return total + 1
    try:
        return float(retry_after) if retry_after else None
    except ValueError:
        return None


class Budget:
    """Persistent spend tracker. Thread safe. Saves after every call."""

    def __init__(self, limit_usd: float | None = None, path: Path | None = None):
        if limit_usd is None:
            limit_usd = float(os.environ.get("GPUPROOF_BUDGET_USD", "8.00"))
        self.limit = limit_usd
        self.path = Path(path) if path else TRACE_DIR / "spend.json"
        self._lock = threading.Lock()
        self._reserved = 0.0
        self.state = {"spent_usd": 0.0, "calls": 0, "prompt_tokens": 0,
                      "completion_tokens": 0, "cached_tokens": 0, "by_task": {}}
        if self.path.exists():
            self.state.update(json.loads(self.path.read_text()))

    @property
    def spent(self) -> float:
        return self.state["spent_usd"]

    def reserve(self, worst_case_usd: float) -> float:
        with self._lock:
            if self.state["spent_usd"] + self._reserved + worst_case_usd > self.limit:
                raise BudgetExceeded(
                    f"refused: spent ${self.state['spent_usd']:.4f} + reserved ${self._reserved:.4f}"
                    f" + this call ${worst_case_usd:.4f} > limit ${self.limit:.2f}")
            self._reserved += worst_case_usd
            return worst_case_usd

    def release(self, amount: float) -> None:
        with self._lock:
            self._reserved = max(self._reserved - amount, 0.0)

    def record(self, task: str, prompt_tokens: int, completion_tokens: int,
               cached_tokens: int, cost: float) -> None:
        # Several processes (the server, a scan, an eval) can share one spend file. Lock it, re-read it,
        # add this call, and write it back, so no process overwrites another's calls.
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, open(self.path.with_suffix(".lock"), "w") as lk:
            fcntl.flock(lk, fcntl.LOCK_EX)
            if self.path.exists():
                try:
                    self.state.update(json.loads(self.path.read_text()))
                except json.JSONDecodeError:
                    pass
            self._record_locked(task, prompt_tokens, completion_tokens, cached_tokens, cost)

    def _record_locked(self, task, prompt_tokens, completion_tokens, cached_tokens, cost) -> None:
        if True:
            s = self.state
            s["spent_usd"] = round(s["spent_usd"] + cost, 8)
            s["calls"] += 1
            s["prompt_tokens"] += prompt_tokens
            s["completion_tokens"] += completion_tokens
            s["cached_tokens"] += cached_tokens
            t = s["by_task"].setdefault(task, {"calls": 0, "usd": 0.0})
            t["calls"] += 1
            t["usd"] = round(t["usd"] + cost, 8)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(s, indent=2))
            tmp.replace(self.path)


class Tracer:
    def __init__(self, path: Path):
        self.path = path
        self._lock = threading.Lock()

    def log(self, **row) -> None:
        row = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **row}
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a") as f:
                f.write(json.dumps(row) + "\n")


@dataclass
class Reply:
    text: str
    prompt_tokens: int
    completion_tokens: int
    cached_tokens: int
    cost: float


class EmberClient:
    """OpenAI-compatible chat client for Muse Ember."""

    is_mock = False

    def __init__(self, budget: Budget, api_key: str, reasoning_effort: str = "low",
                 timeout: float = 120.0, base_url: str = BASE_URL, model: str = MODEL_ID,
                 prices: tuple | None = None, trace_name: str = "trace.jsonl"):
        self.budget = budget
        self.model = model
        self.prices = prices or (PRICE_IN, PRICE_CACHED, PRICE_OUT)
        self.reasoning_effort = reasoning_effort
        self.max_wait = float(os.environ.get("GPUPROOF_AI_MAX_WAIT", "30"))  # seconds; scans can raise it
        self.tracer = Tracer(TRACE_DIR / trace_name)
        # Ember allows 60 requests a minute per key (x-ratelimit-limit-requests). Pace below it so a
        # big scan runs steadily instead of hitting 429s. GPUPROOF_RPM=0 turns pacing off.
        rpm = float(os.environ.get("GPUPROOF_RPM", "55" if model == MODEL_ID else "0"))
        self._gap = 60.0 / rpm if rpm > 0 else 0.0
        self._pace_lock = threading.Lock()
        self._next_slot = 0.0
        self.http = httpx.Client(base_url=base_url, timeout=timeout,
                                 headers={"Authorization": f"Bearer {api_key}"})
        # Section 11 item 1: turned off automatically if the API rejects them.
        self.send_effort = True
        self.send_json_mode = True

    def _pace(self) -> None:
        if not self._gap:
            return
        with self._pace_lock:
            now = time.monotonic()
            slot = max(now, self._next_slot)
            self._next_slot = slot + self._gap
        if slot > now:
            time.sleep(slot - now)

    def _body(self, system: str, user: str, max_tokens: int) -> dict:
        body = {"model": self.model,
                "messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}],
                "max_completion_tokens": max_tokens}
        if self.send_effort:
            body["reasoning_effort"] = self.reasoning_effort
        if self.send_json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    def chat(self, task: str, system: str, user: str, max_tokens: int = 900) -> Reply:
        est_in = estimate_input_tokens(system, user)
        if est_in > MAX_INPUT_TOKENS:
            raise LLMError(f"input too large ({est_in} est. tokens); never send over 200K")
        worst = usage_cost(est_in, max_tokens, prices=self.prices)
        last_err = None
        for attempt in range(8):
            self._pace()
            held = self.budget.reserve(worst)
            try:
                r = self.http.post("/chat/completions", json=self._body(system, user, max_tokens))
            except httpx.HTTPError as e:
                self.budget.release(held)
                last_err = e
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 400 and self._drop_rejected_param(r.text):
                self.budget.release(held)
                continue
            if r.status_code in (429, 500, 502, 503, 504):
                self.budget.release(held)
                last_err = LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
                # Free tiers say how long to wait ("try again in 5m6.72s"). Short waits are honoured;
                # long ones (e.g. a daily token cap) fail fast with a clear message instead of hanging.
                wait = parse_wait(r.text, r.headers.get("retry-after")) or min(2 ** attempt + 1, 60)
                if wait > self.max_wait:
                    self.tracer.log(task=task, model=self.model, system=system, user=trace_safe(user),
                                    error=f"HTTP {r.status_code}: {r.text[:500]}")
                    raise LLMError(f"The AI provider ({self.model}) is rate-limited for about "
                                   f"{int(wait // 60)} min {int(wait % 60)} s"
                                   + (" (daily token limit reached)" if "per day" in r.text else "")
                                   + ". Try again later or switch provider (GPUPROOF_AI / COMPARE_MODEL).")
                time.sleep(wait)
                continue
            if r.status_code != 200:
                self.budget.release(held)
                self.tracer.log(task=task, model=self.model, system=system, user=trace_safe(user),
                                error=f"HTTP {r.status_code}: {r.text[:1000]}")
                raise LLMError(f"HTTP {r.status_code}: {r.text[:500]}")
            data = r.json()
            u = data.get("usage") or {}
            pt = int(u.get("prompt_tokens", 0))
            ct = int(u.get("completion_tokens", 0))
            cached = int((u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0)
            cost = usage_cost(pt, ct, cached, self.prices)
            self.budget.record(task, pt, ct, cached, cost)
            self.budget.release(held)
            msg = (data.get("choices") or [{}])[0].get("message") or {}
            text = msg.get("content") or ""
            self.tracer.log(task=task, model=self.model, system=system, user=trace_safe(user), response=text,
                            usage=u, cost_usd=round(cost, 8),
                            finish_reason=(data.get("choices") or [{}])[0].get("finish_reason"))
            return Reply(text, pt, ct, cached, cost)
        raise LLMError(f"gave up after retries: {last_err}")

    def _drop_rejected_param(self, err_text: str) -> bool:
        low = err_text.lower()
        if self.send_effort and "reasoning" in low:
            self.send_effort = False
            return True
        # Only drop JSON mode if the provider says the setting itself is unsupported, not when the model's
        # output failed JSON validation (that is exactly when JSON mode should stay on).
        if self.send_json_mode and "response_format" in low and any(w in low for w in ("not supported", "unsupported", "unknown", "unrecognized")):
            self.send_json_mode = False
            return True
        return False


def make_compare_client():
    """Second provider for model comparison (default: Groq free tier, OpenAI compatible).

    Uses its own spend file and trace so the Ember submission trace stays clean.
    Free tier means price 0, but the budget still counts calls.
    """
    key = os.environ.get("COMPARE_API_KEY", "").strip()
    if not key:
        raise SystemExit("Set COMPARE_API_KEY in .env (Groq key from console.groq.com).")
    base = os.environ.get("COMPARE_BASE_URL", "https://api.groq.com/openai/v1")
    model = os.environ.get("COMPARE_MODEL", "openai/gpt-oss-120b")
    prices = tuple(float(x) for x in os.environ.get("COMPARE_PRICE", "0,0,0").split(","))
    budget = Budget(limit_usd=float(os.environ.get("COMPARE_BUDGET_USD", "1.00")),
                    path=TRACE_DIR / "spend_compare.json")
    c = EmberClient(budget, key, base_url=base, model=model, prices=prices,
                    trace_name="trace_compare.jsonl")
    c.send_effort = False  # most other providers reject reasoning_effort
    return c


def live_enabled() -> bool:
    """Ember is called only when explicitly switched on (GPUPROOF_LIVE=1 or --live)."""
    return os.environ.get("GPUPROOF_LIVE", "") == "1"


def make_ai_client(budget: Budget | None = None):
    """Model for the app's AI features (rules, SLA and readiness analysis), chosen by GPUPROOF_AI:
         ember  (default) Muse Ember, the main model. Needs MODEL_API_KEY and GPUPROOF_LIVE=1;
                without them it falls back to the offline mock, so nothing is spent by accident
         mock   offline, free
         groq   OpenAI's open gpt-oss on Groq's free tier (COMPARE_API_KEY), comparison only
         openai OpenAI API (OPENAI_API_KEY, OPENAI_MODEL, OPENAI_PRICE="in,cached,out" USD per 1M)
    """
    which = os.environ.get("GPUPROOF_AI", "ember").lower()
    if which == "groq":
        return make_compare_client()
    if which == "openai":
        key = os.environ.get("OPENAI_API_KEY", "").strip()
        model = os.environ.get("OPENAI_MODEL", "").strip()
        price = os.environ.get("OPENAI_PRICE", "").strip()
        if not (key and model and price):
            raise SystemExit("Set OPENAI_API_KEY, OPENAI_MODEL and OPENAI_PRICE (in,cached,out per 1M) in .env.")
        b = Budget(limit_usd=float(os.environ.get("OPENAI_BUDGET_USD", "2.00")), path=TRACE_DIR / "spend_openai.json")
        c = EmberClient(b, key, base_url="https://api.openai.com/v1", model=model,
                        prices=tuple(float(x) for x in price.split(",")), trace_name="trace_openai.jsonl")
        c.send_effort = False
        return c
    if which == "ember":
        return make_client(budget)
    from .mock import MockClient
    return MockClient(budget or Budget())


def make_client(budget: Budget | None = None, force_mock: bool = False):
    """Real Ember only if MODEL_API_KEY is set AND live mode is on; otherwise the free mock."""
    budget = budget or Budget()
    key = os.environ.get("MODEL_API_KEY", "").strip()
    if key and live_enabled() and not force_mock:
        return EmberClient(budget, key, os.environ.get("GPUPROOF_EFFORT", "low"))
    from .mock import MockClient
    return MockClient(budget)


def parse_json(text: str) -> dict:
    """Parse model output as JSON, tolerating code fences or leading prose."""
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`")
        t = t[t.find("\n") + 1:] if "\n" in t else t
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        a, b = t.find("{"), t.rfind("}")
        if a >= 0 and b > a:
            return json.loads(t[a:b + 1])
        raise
