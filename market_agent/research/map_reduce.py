from __future__ import annotations

import asyncio
import contextvars
import re
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable
from urllib.parse import urlsplit, urlunsplit

import httpx
from pydantic import ValidationError
from strands import Agent, ModelRetryStrategy
from strands.agent.conversation_manager import NullConversationManager
from strands.types import exceptions as strands_exceptions
from strands.types.agent import Limits

from market_agent.guards.evidence import _walk_urls, extract_evidence_urls, get_evidence
from market_agent.research.model_factory import RETRYABLE_MODEL_ERRORS, build_model, is_retryable_model_error
from market_agent.schemas.research import MapReduceResult, ModelSelection, PrefetchBundle, SpecialistBucket, SpecialistDigest

MAX_BUCKETS, MAX_DEPTH = 4, 1
WORKER_MAX_TURNS, WORKER_TOTAL_TOKENS, WORKER_STRUCTURED_OUTPUT_ATTEMPTS = 3, 6500, 2
BUCKET_SLICE_MAX_CHARS, FALLBACK_SLICE_MAX_CHARS = 3500, 1200

BUCKET_ORDER: tuple[SpecialistBucket, ...] = ("equities_metals", "crypto", "macro_topics", "catalysts_synthesis")
_BARE_URL_RE = re.compile(r"https?://[^\s<>\"'`)\]]+", re.IGNORECASE)
_URL_TRAILING_PUNCT, _URL_KEYS = ".,);:!?'\"]}", ("url", "link", "href", "canonical_url", "canonicalUrl")
_EQUITY_CATEGORIES = frozenset({"equities", "metals", "ticker"})
_SCOPE_CATALYST_KEYS, _PRICE_KEYS = ("instructions", "question", "catalysts", "focus"), ("price", "usd", "change_1d_pct", "usd_24h_change", "as_of")

_WORKER_EXECUTION_ERRORS = (
    *RETRYABLE_MODEL_ERRORS,
    RuntimeError, ValueError, TypeError, KeyError, OSError, ValidationError, httpx.HTTPError,
    strands_exceptions.ConcurrencyException, strands_exceptions.ContextWindowOverflowException,
    strands_exceptions.EventLoopException, strands_exceptions.MaxTokensReachedException,
    strands_exceptions.ProviderTokenCountError, strands_exceptions.StructuredOutputException,
)


def _normalize_url(raw: Any) -> str | None:
    if not isinstance(raw, str) or not (cleaned := raw.strip().rstrip(_URL_TRAILING_PUNCT)):
        return None
    try:
        parts = urlsplit(cleaned)
        _ = parts.port
    except ValueError:
        return None
    if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
        return None
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, parts.fragment))


def _format_price_row(symbol: str, info: Any) -> str:
    return " | ".join([str(symbol)] + [f"{k}={info[k]}" for k in _PRICE_KEYS if info.get(k) not in (None, "")]) if isinstance(info, dict) else f"{symbol}: {info}"


def _first_text(item: dict[str, Any], keys: tuple[str, ...]) -> str:
    for key in keys:
        if isinstance((val := item.get(key)), str) and val.strip():
            return val.strip()
    return ""


def _format_item_row(item: Any) -> str:
    if not isinstance(item, dict):
        return str(item).strip()
    parts = [_first_text(item, ("source", "ticker", "topic")), _first_text(item, ("title",)), _first_text(item, ("published",)), _first_text(item, ("summary", "content"))[:240]]
    if url := _first_text(item, _URL_KEYS):
        parts.append(f"url={url}")
    return " | ".join(p for p in parts if p)


def _classify_news_item(item: dict[str, Any]) -> SpecialistBucket:
    cat = str(item.get("category") or "").strip().lower()
    if item.get("catalyst") or cat == "catalyst":
        return "catalysts_synthesis"
    if item.get("coin") or cat == "crypto":
        return "crypto"
    return "equities_metals" if (item.get("ticker") or item.get("symbol") or cat in _EQUITY_CATEGORIES) else "macro_topics"


def _format_scope_lines(scope: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for key in _SCOPE_CATALYST_KEYS:
        val = scope.get(key)
        text = val.strip() if isinstance(val, str) else (", ".join(s for x in val if (s := str(x).strip())) if isinstance(val, list) else "")
        if text:
            out.append(f"Scope {key}: {text}")
    return out


def _append_news_rows(bundle: PrefetchBundle, grouped: dict[SpecialistBucket, list[str]]) -> None:
    for item in bundle.news_items:
        if row := _format_item_row(item):
            grouped[_classify_news_item(item) if isinstance(item, dict) else "macro_topics"].append(row)
    grouped["macro_topics"].extend(row for item in bundle.rss_items if (row := _format_item_row(item)))


def partition_bundle_into_buckets(bundle: PrefetchBundle, scope: dict[str, Any]) -> dict[str, str]:
    grouped: dict[SpecialistBucket, list[str]] = {name: [] for name in BUCKET_ORDER}
    grouped["equities_metals"] = [_format_price_row(s, i) for s, i in bundle.prices.items()]
    grouped["crypto"] = [_format_price_row(c, i) for c, i in bundle.crypto.items()]
    _append_news_rows(bundle, grouped)
    if not any(grouped.values()) and bundle.compact_text.strip():
        grouped["catalysts_synthesis"].append(bundle.compact_text.strip())
    if scope:
        grouped["catalysts_synthesis"].extend(_format_scope_lines(scope))
    buckets = {n: t[:BUCKET_SLICE_MAX_CHARS] for n in BUCKET_ORDER if (t := "\n".join(grouped[n]).strip())}
    return dict(list(buckets.items())[:MAX_BUCKETS])


def extract_bundle_urls(bundle: PrefetchBundle) -> set[str]:
    raw_urls: set[str] = set()
    _walk_urls([bundle.prices, bundle.crypto, bundle.news_items, bundle.rss_items], raw_urls)
    if bundle.compact_text:
        raw_urls.update(_BARE_URL_RE.findall(bundle.compact_text))
    return {norm for candidate in raw_urls if (norm := _normalize_url(candidate))}


def ground_digest_urls(digest: SpecialistDigest, allowed_urls: set[str]) -> SpecialistDigest:
    combined = set(allowed_urls) | extract_evidence_urls(get_evidence())
    normalized_allowed = {norm for url in combined if (norm := _normalize_url(url))}
    kept = [url for url in digest.cited_urls if _normalize_url(url) in normalized_allowed]
    update: dict[str, Any] = {"cited_urls": kept} if len(kept) == len(digest.cited_urls) else {"cited_urls": kept, "grounded": False}
    return digest.model_copy(update=update)


def compute_synth_token_budget(worker_tokens: int, total_cap: int = 48000, floor: int = 12000) -> int:
    return max(floor, total_cap - max(0, int(worker_tokens)))


def _default_worker_builder(bucket: str, selection: ModelSelection) -> Agent:
    model = build_model(
        selection.model_spec,
        thinking_level=selection.thinking_level,
        max_output_tokens=selection.max_output_tokens,
    )
    prompt = f"Read-only financial research specialist for bucket '{bucket}'. Summarize ONLY supplied data into SpecialistDigest; cite ONLY verbatim supplied URLs."
    return Agent(model=model, tools=[], system_prompt=prompt, structured_output_model=SpecialistDigest, callback_handler=None, sort_tools=True, context_manager=False, conversation_manager=NullConversationManager(), retry_strategy=ModelRetryStrategy(max_attempts=2, initial_delay=1, max_delay=4))


def _default_step_down(selection: ModelSelection) -> ModelSelection | None:
    return ModelSelection(tier=selection.tier, model_spec=selection.fallback_chain[0], thinking_level="low", max_output_tokens=selection.max_output_tokens, fallback_chain=selection.fallback_chain[1:], reason=f"step_down:{selection.model_spec}") if selection.fallback_chain else None


def _extract_result_tokens(result: Any) -> int:
    ctx = getattr(result, "invocation_context", None)
    usage = getattr(ctx, "usage", None) if ctx is not None else None
    raw = usage.get("totalTokens", 0) if isinstance(usage, dict) else 0
    return raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else 0


def _extract_digest(result: Any, bucket: SpecialistBucket) -> SpecialistDigest | None:
    raw = getattr(result, "structured_output", None)
    if isinstance(raw, dict):
        try:
            raw = SpecialistDigest.model_validate(raw)
        except ValidationError:
            return None
    if not isinstance(raw, SpecialistDigest):
        return None
    return raw.model_copy(update={"bucket": bucket}) if raw.bucket != bucket else raw


async def _invoke_once(bucket: str, prompt: str, selection: ModelSelection, builder: Callable[..., Any]) -> Any:
    limits = Limits(turns=WORKER_MAX_TURNS, total_tokens=WORKER_TOTAL_TOKENS, output_tokens=selection.max_output_tokens, structured_output_attempts=WORKER_STRUCTURED_OUTPUT_ATTEMPTS)
    return await builder(bucket, selection).invoke_async(prompt, limits=limits)


async def _run_bucket_worker(
    bucket: SpecialistBucket, slice_text: str, selection: ModelSelection,
    step_down: Callable[[ModelSelection], ModelSelection | None], builder: Callable[..., Any],
) -> tuple[SpecialistBucket, SpecialistDigest | None, int]:
    prompt = f"Bucket: {bucket}\n\nData:\n{slice_text}"
    try:
        result = await _invoke_once(bucket, prompt, selection, builder)
    except _WORKER_EXECUTION_ERRORS as exc:
        fallback_sel = step_down(selection) if is_retryable_model_error(exc) else None
        if fallback_sel is None:
            return bucket, None, 0
        try:
            result = await _invoke_once(bucket, prompt, fallback_sel, builder)
        except _WORKER_EXECUTION_ERRORS:
            return bucket, None, 0
    return bucket, _extract_digest(result, bucket), _extract_result_tokens(result)


def _run_workers(work_items: list[tuple[SpecialistBucket, str, ModelSelection]], step_down: Callable[[ModelSelection], ModelSelection | None], builder: Callable[..., Any]) -> list[Any]:
    async def _gather() -> list[Any]:
        return list(await asyncio.gather(*(_run_bucket_worker(b, s, sel, step_down, builder) for b, s, sel in work_items), return_exceptions=True))
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_gather())
    with ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(contextvars.copy_context().run, asyncio.run, _gather()).result()


def _add_fallback(bucket: str, slice_text: str, failed: list[str], slices: list[str]) -> None:
    failed.append(bucket)
    slices.append(f"[{bucket}] {slice_text[:FALLBACK_SLICE_MAX_CHARS]}")


def _collect_outcomes(work_items: list[tuple[SpecialistBucket, str, ModelSelection]], outcomes: list[Any], allowed_urls: set[str], failed: list[str], slices: list[str]) -> tuple[list[SpecialistDigest], int]:
    digests, worker_tokens = [], 0
    for (bucket_name, slice_text, _), outcome in zip(work_items, outcomes):
        if isinstance(outcome, _WORKER_EXECUTION_ERRORS):
            _add_fallback(bucket_name, slice_text, failed, slices)
            continue
        if isinstance(outcome, BaseException):
            raise outcome
        _, digest, tokens = outcome
        worker_tokens += tokens
        if digest is None:
            _add_fallback(bucket_name, slice_text, failed, slices)
        else:
            digests.append(ground_digest_urls(digest, allowed_urls))
    return digests, worker_tokens


def run_map_reduce(
    bundle: PrefetchBundle, scope: dict[str, Any], worker_models: dict[str, ModelSelection],
    step_down_fn: Callable[[ModelSelection], ModelSelection | None] | None = None,
    agent_builder: Callable[..., Any] | None = None,
) -> MapReduceResult:
    buckets = partition_bundle_into_buckets(bundle, scope)
    if not buckets:
        return MapReduceResult()
    step_down = step_down_fn or _default_step_down
    builder = agent_builder or _default_worker_builder
    work_items, failed, slices = [], [], []
    default_sel = worker_models.get("default") or next(iter(worker_models.values()), None)
    for bucket_name, slice_text in buckets.items():
        if (selection := worker_models.get(bucket_name, default_sel)) is None:
            _add_fallback(bucket_name, slice_text, failed, slices)
        else:
            work_items.append((bucket_name, slice_text, selection))
    outcomes = _run_workers(work_items, step_down, builder) if work_items else []
    digests, worker_tokens = _collect_outcomes(work_items, outcomes, extract_bundle_urls(bundle), failed, slices)
    return MapReduceResult(digests=digests, worker_tokens=worker_tokens, failed_buckets=failed, fallback_slices=slices)


def format_map_reduce_brief(result: MapReduceResult) -> str:
    sections: list[str] = []
    for d in result.digests:
        lines = [f"Bucket: {d.bucket} (grounded={d.grounded})", f"Summary: {d.summary}"]
        lines.extend(f"{lbl}: {'; '.join(vals)}" for lbl, vals in (("Key moves", d.key_moves), ("Catalysts", d.catalysts), ("Risks", d.risks)) if vals)
        if d.cited_urls:
            lines.append("Cited URLs: " + ", ".join(d.cited_urls))
        sections.append("\n".join(lines))
    if result.fallback_slices:
        sections.append("Fallback Raw Data:\n" + "\n".join(result.fallback_slices))
    return "\n\n".join(sections)


__all__ = [
    "BUCKET_ORDER", "BUCKET_SLICE_MAX_CHARS", "FALLBACK_SLICE_MAX_CHARS", "MAX_BUCKETS", "MAX_DEPTH",
    "WORKER_MAX_TURNS", "WORKER_STRUCTURED_OUTPUT_ATTEMPTS", "WORKER_TOTAL_TOKENS",
    "compute_synth_token_budget", "extract_bundle_urls", "format_map_reduce_brief",
    "ground_digest_urls", "partition_bundle_into_buckets", "run_map_reduce",
]
