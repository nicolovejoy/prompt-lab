"""Shared utilities for Prompt-Labs pipeline scripts."""

import sys
import time
from datetime import datetime
from pathlib import Path

import httpx
from anthropic import Anthropic, APIConnectionError, APITimeoutError, RateLimitError
from dotenv import load_dotenv

import pricing

REPO_DIR = Path(__file__).resolve().parent


def load_env():
    """Load environment variables: .env then .env.local (gitignored, holds secrets).

    .env has non-secret defaults; .env.local has secrets. Later files don't
    override earlier ones. Both are absolute paths under REPO_DIR, so they load
    correctly even when invoked from launchd with a different working dir.

    (The old ~/.claude/synthesizer.env fallback was retired 2026-06-06 — it was
    a strict subset of .env.local, which always wins by loading first.)
    """
    for env_file in [REPO_DIR / ".env", REPO_DIR / ".env.local"]:
        if env_file.exists():
            load_dotenv(env_file, override=False)

def get_client(**kwargs) -> Anthropic:
    """Anthropic client with an explicit request timeout.

    The SDK's default timeout doesn't reliably fire on a half-open socket
    (seen 2026-08-19: a nightly send-review.py run hung 6+ hours on an
    ESTABLISHED-but-silent connection to api.anthropic.com, never raising,
    so call_claude's retry logic never got a chance to run). An explicit
    httpx-level ceiling forces a raise within minutes regardless.
    """
    from httpx import Timeout
    kwargs.setdefault("timeout", Timeout(300.0, connect=10.0))
    return Anthropic(**kwargs)


HAIKU = "claude-haiku-4-5-20251001"
SONNET = "claude-sonnet-5-6"
OPUS = "claude-opus-4-6"
OPUS_47 = "claude-opus-4-7"
OPUS_55 = "claude-opus-5-5"
SONNET_55 = "claude-sonnet-5-5"

# Prices live in the model_prices table (see pricing.py), refreshed nightly
# from Anthropic's pricing page. Loaded on the first estimate, not at import,
# so importing this module never opens a database.
_price_book = None


# A wall-clock second that the monotonic clock never saw is a second this
# process did not run — the host was suspended. Anything past this is far beyond
# scheduler noise and worth shouting about.
HOST_SLEEP_THRESHOLD_S = 30.0


def describe_elapsed(wall_s: float, awake_s: float) -> str:
    """Render one call's elapsed time, naming host sleep when it happened.

    Wall time and awake time diverge only when the machine suspends mid-call,
    and that divergence is the single most misread number in this repo. The
    2026-08-19->20 review logged 11,942s (3h19m) for one API call; ~11,350s of
    that was a sleeping Mac and ~640s was real work. Because httpx's read
    timeout is monotonic, the 300s ceiling correctly never fired, and because
    duration_ms is wall-clock, it correctly reported 3h19m. Both were right.
    Reading only the wall number cost three nights and nearly bought a
    wall-clock deadline that would have aborted every healthy run.
    """
    slept_s = wall_s - awake_s
    if slept_s < HOST_SLEEP_THRESHOLD_S:
        return f"{wall_s:.1f}s"
    return (f"{wall_s:.1f}s wall / {awake_s:.1f}s awake — "
            f"HOST SLEPT ~{slept_s / 60:.0f}min mid-call; "
            f"the wall figure is not API latency")


class NoToolCallError(RuntimeError):
    """The model finished without a usable call to the tool it was given."""


def _tool_input(resp, tool_name: str) -> dict:
    """The tool call's arguments, or NoToolCallError saying what came instead.

    Only a `tool_use` stop is trusted: one cut off at max_tokens, or stopped
    with schema_enforcement_failed, can carry a half-written call. Blocks are
    matched by type because a thinking block normally comes first.
    """
    if resp.stop_reason == "tool_use":
        for block in resp.content:
            if block.type == "tool_use" and block.name == tool_name:
                return block.input
    raise NoToolCallError(
        f"no usable {tool_name} call: stop_reason={resp.stop_reason}, "
        f"blocks={[b.type for b in resp.content]}, "
        f"output_tokens={resp.usage.output_tokens}")


def call_claude(client: Anthropic, *, model: str, system: str, user_msg: str,
                tool: dict, max_tokens: int = 16384, max_retries: int = 3) -> dict:
    """Call Claude API with tool use for structured output.

    Returns {parsed, input_tokens, output_tokens, duration_ms, awake_ms, model}.

    Every attempt logs its start timestamp. Without one, a slow overnight run is
    undiagnosable after the fact beyond "it took a while" — which is exactly
    where the 2026-08-19->20 investigation started.

    The request is streamed and reassembled, not fetched in one shot. A
    non-streaming call is silent on the wire until the whole tool output is
    generated — 60-100s for the review email's 16k-token call — and on three
    post-wake mornings (2026-10-21, -22, -24) that silence was fatal: every
    sub-10s call in the same run succeeded, and the review call alone hit the
    300s read timeout nine times over (3 SDK retries x 3 attempts) with no
    bytes received. Streaming keeps bytes flowing: the API pings every ~30s
    before the first delta, so a healthy connection never looks dead and a
    dead one fails fast. The SDK reassembles the final message, so callers see
    the same shape as before.

    Streaming has one cost: once the response has started, a dropped
    connection surfaces as a raw httpx error from iteration, not as the SDK's
    APIConnectionError, and the SDK's own retries do not cover it. On
    2026-10-28 the server cut the review stream ~60s in and the job died on
    attempt 1/3. httpx.TransportError is therefore retried alongside the SDK's
    connection errors.

    Sonnet 5.6 rejects a forced tool_choice and always thinks first, so the
    tool is asked for in the message rather than forced, and an answer without
    a usable call is retried like a dropped connection. Thinking counts toward
    max_tokens, which is why the default is far above the size of any answer.
    """
    request = f"{user_msg}\n\nAnswer by calling the {tool['name']} tool."
    for attempt in range(max_retries):
        try:
            t0, m0 = time.time(), time.monotonic()
            print(f"  call_claude attempt {attempt + 1}/{max_retries} "
                  f"({model}, max_tokens={max_tokens}) at "
                  f"{datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')}",
                  flush=True)
            with client.messages.stream(
                model=model,
                max_tokens=max_tokens,
                system=system,
                messages=[{"role": "user", "content": request}],
                tools=[tool],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
            ) as stream:
                resp = stream.get_final_message()
            wall_s, awake_s = time.time() - t0, time.monotonic() - m0
            parsed = _tool_input(resp, tool["name"])
            print(f"  call_claude ok in {describe_elapsed(wall_s, awake_s)}",
                  flush=True)
            return {
                "parsed": parsed,
                "input_tokens": resp.usage.input_tokens,
                "output_tokens": resp.usage.output_tokens,
                "duration_ms": int(wall_s * 1000),
                "awake_ms": int(awake_s * 1000),
                "model": model,
            }
        except RateLimitError:
            if attempt < max_retries - 1:
                wait = 2 ** (attempt + 1)
                print(f"  Rate limited, waiting {wait}s...", flush=True)
                time.sleep(wait)
            else:
                raise
        except (APITimeoutError, APIConnectionError, httpx.TransportError,
                NoToolCallError) as e:
            elapsed = describe_elapsed(time.time() - t0, time.monotonic() - m0)
            if attempt < max_retries - 1:
                wait = 2 ** (attempt + 1)
                print(f"  {type(e).__name__} after {elapsed} ({e}), "
                      f"retrying in {wait}s...", flush=True)
                time.sleep(wait)
            else:
                print(f"  {type(e).__name__} after {elapsed} ({e}), giving up.",
                      flush=True)
                raise


def _get_price_book():
    global _price_book
    if _price_book is None:
        try:
            _price_book = pricing.load_price_book()
        except Exception as e:  # noqa: BLE001
            # A log estimate is not worth failing a run over; the seed prices
            # are the last known-good table.
            print(f"  WARN: could not read model_prices ({type(e).__name__}: "
                  f"{e}); estimating from the seed prices.", file=sys.stderr)
            _price_book = pricing.PriceBook.from_seed()
    return _price_book


def estimate_cost_cents(model: str, input_tokens: int, output_tokens: int) -> float:
    """Cents for one call at today's price. An unpriced model is 0.0, warned once."""
    usd = _get_price_book().cost_usd(
        model, None, input_tokens=input_tokens, cache_read_tokens=0,
        cache_write_5m_tokens=0, cache_write_1h_tokens=0,
        output_tokens=output_tokens)
    return usd * 100.0
