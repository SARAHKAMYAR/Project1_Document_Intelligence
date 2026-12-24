"""Gemini calls with a disk cache, bounded retries and usage logging.

Every answer is stored in a JSONL cache keyed by a hash of (model, prompt version,
system instruction, schema, user content). Re-running an experiment never repeats a
successful call, which matters on the free tier (daily request limits).
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODEL = "gemini-3.5-flash-lite"
# Paid-tier list prices, USD per 1M tokens (input, output), read 2026-12-18 from
# https://ai.google.dev/gemini-api/docs/pricing (same table as Step 9). Real spend is $0 (free tier); the
# estimate shows what the same traffic would cost on a paid key.
PRICES = {"gemini-3.5-flash-lite": (0.30, 2.50), "gemini-3.1-flash-lite": (0.25, 1.50)}


def est_cost_usd(model: str, in_tok: int, out_tok: int) -> float | None:
    p = PRICES.get(model)
    return None if p is None else round((in_tok * p[0] + out_tok * p[1]) / 1e6, 6)

# What each model accepts (measured 2026-12-18 with one probe call each, docs/09 §2):
#   thinking: thinking_level value or None; schema: "strict" (response_json_schema) or "prompt"
#   (JSON mode + schema written into the prompt); inline_system: system text sent inside the prompt.
MODEL_SETTINGS = {
    "gemini-3.5-flash-lite": {"thinking": "minimal", "schema": "strict", "inline_system": False},
    "gemini-3.1-flash-lite": {"thinking": "minimal", "schema": "strict", "inline_system": False},
    "gemini-3.5-flash": {"thinking": "minimal", "schema": "strict", "inline_system": False},
    "gemini-3.8-flash": {"thinking": "minimal", "schema": "strict", "inline_system": False},
    # strict schema: "too many states". Free tier allows ~15K tokens/min and one contract is 9-14K tokens,
    # answers take 100-215 s: so one call at a time, >= 65 s apart, long timeout (docs/09 §6).
    "gemma-4-31b-it": {"thinking": None, "schema": "prompt", "inline_system": True,
                       "workers": 1, "min_gap": 65, "timeout": 600},
}


def parse_json(text: str):
    """JSON from a model answer; tolerates ```json fences and text around one object."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else t
        t = t.rsplit("```", 1)[0]
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        a, b = t.find("{"), t.rfind("}")
        if a != -1 and b > a:
            return json.loads(t[a:b + 1])
        raise
_lock = threading.Lock()


@dataclass
class LLMResult:
    key: str
    text: str | None
    data: object | None
    in_tok: int
    out_tok: int
    seconds: float
    finish: str | None
    error: str | None
    cached: bool
    attempts: int = 0                  # API attempts made (0 = answered from cache)
    wall_seconds: float = 0.0          # all attempts + waits between them
    retry_errors: tuple = ()           # short error code of each failed attempt, e.g. ("503", "429")


def _key(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode()); h.update(b"\x00")
    return h.hexdigest()[:24]


class MissingKeyError(RuntimeError):
    """No GEMINI_API_KEY: a setup error, so it is not retried (v1.0.1 fix; before, it waited ~5.5 min)."""


class Gemini:
    def __init__(self, cache: Path | None, model: str = DEFAULT_MODEL, thinking: str | None = "minimal"):
        """cache=None: nothing is written to disk (answers contain contract quotes; the API default)."""
        self.settings = MODEL_SETTINGS.get(model, {"thinking": thinking, "schema": "strict", "inline_system": False})
        self.model, self.thinking, self.cache_path = model, self.settings["thinking"], cache
        self._cache: dict[str, dict] = {}
        if cache is not None:
            cache.parent.mkdir(parents=True, exist_ok=True)
        if cache is not None and cache.exists():
            for line in cache.read_text().splitlines():
                r = json.loads(line)
                if r.get("error") is None:
                    self._cache[r["key"]] = r
        self._client = None
        self._pace, self._last = threading.Lock(), 0.0     # min_gap: seconds between call starts
        self.daily_quota_hit = False

    def _client_(self):
        with _lock:                                     # one client for all threads
            if self._client is not None:
                return self._client
            from dotenv import load_dotenv
            from google import genai
            load_dotenv(ROOT / ".env")
            from google.genai import types
            sec = self.settings.get("timeout", 300)     # a call with no timeout once hung for 13 h
            key = os.environ.get("GEMINI_API_KEY")
            if not key:
                raise MissingKeyError("GEMINI_API_KEY is not set")
            self._client = genai.Client(api_key=key,
                                        http_options=types.HttpOptions(timeout=sec * 1000))
            return self._client

    def cached(self, version: str, system: str, user: str, schema: dict | None) -> bool:
        return self._k(version, system, user, schema) in self._cache

    def _k(self, version, system, user, schema) -> str:
        return _key(self.model, version, system, json.dumps(schema, sort_keys=True), user)

    def transcribe(self, version: str, prompt: str, png: bytes, meta: dict | None = None, retries: int = 3) -> LLMResult:
        """Text of one page image (pages without a text layer, Step 3 decision). Cached by image hash."""
        k = _key(self.model, version, "image", prompt, hashlib.sha256(png).hexdigest())
        if k in self._cache:
            r = self._cache[k]
            return LLMResult(k, r["text"], None, r["in_tok"], r["out_tok"], r["seconds"], r["finish"], None, True)
        if self.daily_quota_hit:
            return LLMResult(k, None, None, 0, 0, 0.0, None, "daily quota reached", False)
        from google.genai import types
        from google.genai.errors import ClientError, ServerError
        kw: dict = {"temperature": 0}
        if self.thinking:
            kw["thinking_config"] = types.ThinkingConfig(thinking_level=self.thinking)
        rec = {"key": k, "model": self.model, "version": version, "meta": meta or {}}
        t_all, fails = time.perf_counter(), []
        for attempt in range(retries + 1):
            rec["attempts"] = attempt + 1
            if self.settings.get("min_gap"):
                with self._pace:
                    time.sleep(max(0.0, self._last + self.settings["min_gap"] - time.time()))
                    self._last = time.time()
            t0 = time.perf_counter()
            try:
                r = self._client_().models.generate_content(
                    model=self.model, contents=[types.Part.from_bytes(data=png, mime_type="image/png"), prompt],
                    config=types.GenerateContentConfig(**kw))
                u = r.usage_metadata
                rec.update(text=r.text or "", data=None, seconds=round(time.perf_counter() - t0, 2),
                           in_tok=u.prompt_token_count or 0,
                           out_tok=(u.candidates_token_count or 0) + (u.thoughts_token_count or 0),
                           finish=str(r.candidates[0].finish_reason) if r.candidates else None,
                           error=None if r.candidates else "no answer")   # empty text = blank page: valid, cached
                break
            except (ClientError, ServerError) as e:
                msg = str(e)
                rec.update(text=None, data=None, seconds=0.0, in_tok=0, out_tok=0, finish=None,
                           error=f"{getattr(e, 'code', '?')}: {msg[:300]}")
                fails.append(str(getattr(e, "code", "?")))
                if "PerDay" in msg or "per day" in msg.lower():
                    self.daily_quota_hit = True
                    break
                time.sleep(min(90, 10 * 2 ** attempt))
            except MissingKeyError as e:
                rec.update(text=None, data=None, seconds=0.0, in_tok=0, out_tok=0, finish=None, error=str(e))
                fails.append("MissingKeyError")
                break
            except Exception as e:
                rec.update(text=None, data=None, seconds=0.0, in_tok=0, out_tok=0, finish=None,
                           error=f"{type(e).__name__}: {str(e)[:300]}")
                fails.append(type(e).__name__)
                time.sleep(min(90, 10 * 2 ** attempt))
        rec["wall_seconds"], rec["retry_errors"] = round(time.perf_counter() - t_all, 2), fails
        with _lock:
            if self.cache_path is not None:
                with self.cache_path.open("a") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                if rec["error"] is None:
                    self._cache[k] = rec
        return LLMResult(k, rec.get("text"), None, rec["in_tok"], rec["out_tok"], rec["seconds"],
                         rec.get("finish"), rec["error"], False, rec["attempts"], rec["wall_seconds"], tuple(fails))

    def generate(self, version: str, system: str, user: str, schema: dict | None = None,
                 meta: dict | None = None, retries: int = 5) -> LLMResult:
        k = self._k(version, system, user, schema)
        if k in self._cache:
            r = self._cache[k]
            return LLMResult(k, r["text"], r.get("data"), r["in_tok"], r["out_tok"], r["seconds"], r["finish"], None, True)
        if self.daily_quota_hit:
            return LLMResult(k, None, None, 0, 0, 0.0, None, "daily quota reached", False)
        from google.genai import types
        from google.genai.errors import ClientError, ServerError
        kw: dict = {"temperature": 0}
        if self.thinking:
            kw["thinking_config"] = types.ThinkingConfig(thinking_level=self.thinking)
        contents = user
        if self.settings["inline_system"]:
            contents = f"{system}\n\n=== INPUT ===\n{user}"
        else:
            kw["system_instruction"] = system
        if schema:
            kw["response_mime_type"] = "application/json"
            if self.settings["schema"] == "strict":
                kw["response_json_schema"] = schema
            else:
                contents += "\n\nAnswer with ONE JSON object that follows this JSON Schema exactly:\n" + json.dumps(schema)
        cfg = types.GenerateContentConfig(**kw)
        rec = {"key": k, "model": self.model, "version": version, "meta": meta or {}}
        t_all, fails = time.perf_counter(), []
        for attempt in range(retries + 1):
            rec["attempts"] = attempt + 1
            if self.settings.get("min_gap"):
                with self._pace:
                    time.sleep(max(0.0, self._last + self.settings["min_gap"] - time.time()))
                    self._last = time.time()
            t0 = time.perf_counter()
            try:
                r = self._client_().models.generate_content(model=self.model, contents=contents, config=cfg)
                u = r.usage_metadata
                text = r.text
                data = parse_json(text) if (schema and text) else None
                rec.update(text=text, data=data, seconds=round(time.perf_counter() - t0, 2),
                           in_tok=u.prompt_token_count or 0,
                           out_tok=(u.candidates_token_count or 0) + (u.thoughts_token_count or 0),
                           finish=str(r.candidates[0].finish_reason) if r.candidates else None, error=None)
                if schema and data is None:
                    rec["error"] = f"empty answer (finish={rec['finish']})"
                break
            except json.JSONDecodeError as e:
                rec.update(text=text, data=None, seconds=round(time.perf_counter() - t0, 2), in_tok=0, out_tok=0,
                           finish=None, error=f"invalid JSON: {e}")
                break
            except (ClientError, ServerError) as e:
                msg = str(e)
                rec.update(text=None, data=None, seconds=0.0, in_tok=0, out_tok=0, finish=None,
                           error=f"{getattr(e, 'code', '?')}: {msg[:300]}")
                fails.append(str(getattr(e, "code", "?")))
                if "quotaId" in msg:
                    rec["error"] += " | " + msg[msg.find("quotaId"):][:120]
                if "PerDay" in msg or "per day" in msg.lower():
                    self.daily_quota_hit = True
                    break
                if "InputTokensPerModelPerMinute" in msg and attempt >= 1:
                    break       # one request alone is over the per-minute token limit: waiting cannot help
                time.sleep(min(90, 10 * 2 ** attempt))
            except MissingKeyError as e:
                rec.update(text=None, data=None, seconds=0.0, in_tok=0, out_tok=0, finish=None, error=str(e))
                fails.append("MissingKeyError")
                break
            except Exception as e:                      # network / transport errors: record, retry
                rec.update(text=None, data=None, seconds=0.0, in_tok=0, out_tok=0, finish=None,
                           error=f"{type(e).__name__}: {str(e)[:300]}")
                fails.append(type(e).__name__)
                time.sleep(min(90, 10 * 2 ** attempt))
        rec["wall_seconds"], rec["retry_errors"] = round(time.perf_counter() - t_all, 2), fails
        with _lock:
            if self.cache_path is not None:
                with self.cache_path.open("a") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")
                if rec["error"] is None:
                    self._cache[k] = rec
        return LLMResult(k, rec.get("text"), rec.get("data"), rec["in_tok"], rec["out_tok"], rec["seconds"],
                         rec.get("finish"), rec["error"], False, rec["attempts"], rec["wall_seconds"], tuple(fails))
