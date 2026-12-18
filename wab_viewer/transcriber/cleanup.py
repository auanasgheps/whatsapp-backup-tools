"""Replacement rules, hallucination detection, word alignment, and Stage 2 LLM cleanup."""

from __future__ import annotations

import difflib
import http.client
import json
import re
import urllib.error
import urllib.request
from typing import Any

from ..db_cache import validate_endpoint_url
from .config import (
    _MAX_HTTP_RESPONSE_BYTES,
    TranscriptionError,
    _format_connection_error,
    _open_no_redirect,
    resolve_llm_endpoint,
)
from .tokens import _PUNCT_STRIP_RE

_MAX_REPLACEMENT_RULES = 500
_MAX_REPLACEMENT_CHARS = 32768
_CHUNK_WORD_LIMIT = 1200
_CHUNK_TARGET_WORDS = 900
MIN_SUMMARY_CHARS = 120
MIN_SUMMARY_WORDS = 20
_THINK_TAG_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)


def is_summarizable_transcript(text: str) -> bool:
    """Return True if transcript is long enough to benefit from Stage 2 AI summary."""
    stripped = (text or "").strip()
    return len(stripped) >= MIN_SUMMARY_CHARS and len(stripped.split()) >= MIN_SUMMARY_WORDS


def _validate_replacement_template(pat: re.Pattern[str], dst: str) -> None:
    """Validate that replacement template dst is valid for pat's capturing groups."""
    if pat.groups > 100:
        return
    idx_to_name = {idx: name for name, idx in pat.groupindex.items()}
    dummy_parts = [
        f"(?P<{idx_to_name[i]}>)" if i in idx_to_name else "()" for i in range(1, pat.groups + 1)
    ]
    re.compile("".join(dummy_parts)).sub(dst, "")


def parse_replacement_rules(raw_rules: str) -> list[tuple[re.Pattern[str], str]]:
    """Parse and compile newline-separated 'from -> to' or 're:pattern -> to' rules."""
    if not raw_rules or not raw_rules.strip():
        return []
    if len(raw_rules) > _MAX_REPLACEMENT_CHARS:
        raise ValueError(
            f"Replacement rules exceed maximum length of {_MAX_REPLACEMENT_CHARS} characters"
        )
    compiled: list[tuple[re.Pattern[str], str]] = []
    for line_no, raw_line in enumerate(raw_rules.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "->" not in line:
            raise ValueError(f"Line {line_no}: expected 'pattern -> replacement'")
        left, right = line.split("->", 1)
        src = left.strip()
        dst = right.strip()
        if not src:
            raise ValueError(f"Line {line_no}: pattern before '->' cannot be empty")
        if len(compiled) >= _MAX_REPLACEMENT_RULES:
            raise ValueError(f"Too many replacement rules (maximum {_MAX_REPLACEMENT_RULES})")
        if src.startswith("re:"):
            pattern_str = src[3:].strip()
            if not pattern_str:
                raise ValueError(f"Line {line_no}: regex pattern after 're:' cannot be empty")
            try:
                pat = re.compile(pattern_str)
            except re.error as e:
                raise ValueError(f"Line {line_no}: invalid regex ({e})") from e
        else:
            escaped = re.escape(src)
            if re.match(r"^\w", src):
                escaped = rf"\b{escaped}"
            if re.search(r"\w$", src):
                escaped = rf"{escaped}\b"
            pat = re.compile(escaped, re.IGNORECASE)
        try:
            _validate_replacement_template(pat, dst)
        except (re.error, IndexError) as e:
            raise ValueError(f"Line {line_no}: invalid replacement template ({e})") from e
        compiled.append((pat, dst))
    return compiled


def apply_replacement_rules(text: str, rules: list[tuple[re.Pattern[str], str]]) -> str:
    """Apply compiled deterministic replacement rules sequentially to text."""
    if not text or not rules:
        return text
    result = text
    for pat, dst in rules:
        try:
            result = pat.sub(dst, result)
        except (re.error, IndexError) as e:
            raise ValueError(f"Invalid replacement template {dst!r}: {e}") from e
    if result != text:
        result = re.sub(r" {2,}", " ", result).strip()
    return result


def _apply_rules_or_raise(text: str, rules: list[tuple[re.Pattern[str], str]]) -> str:
    """Apply replacement rules, translating template errors into TranscriptionError."""
    try:
        return apply_replacement_rules(text, rules)
    except ValueError as e:
        raise TranscriptionError(f"Invalid replacement rule: {e}") from e


def _load_effective_replacement_rules(
    cfg: dict[str, Any], chat_prefs: dict[str, Any]
) -> list[tuple[re.Pattern[str], str]]:
    """Compile global rules followed by per-chat override rules."""
    rules: list[tuple[re.Pattern[str], str]] = []
    for raw_rules in (cfg.get("replacements") or "", chat_prefs.get("replacements") or ""):
        if raw_rules.strip():
            try:
                rules.extend(parse_replacement_rules(raw_rules))
            except ValueError as e:
                raise TranscriptionError(f"Invalid replacement rule: {e}") from e
    return rules


def _trailing_repetition_cut_index(text: str) -> int | None:
    """Return word start index of a trailing n-gram repetition loop, or None."""
    words = text.split()
    n_tok = len(words)
    if n_tok < 16:
        return None
    norm = [t.lower().strip(".,!?;:\"'()[]{}") for t in words]
    for n in range(1, 7):
        threshold = 8 if n == 1 else 6
        if n_tok < n * threshold:
            continue
        gram = tuple(norm[n_tok - n :])
        if not any(gram):
            continue
        streak = 1
        pos = n_tok - n
        while pos - n >= 0 and tuple(norm[pos - n : pos]) == gram:
            streak += 1
            pos -= n
        if streak >= threshold:
            return pos
    return None


def strip_hallucinated_tail(text: str) -> str:
    """Trim a trailing Whisper repetition loop while preserving legitimate speech before it."""
    cut = _trailing_repetition_cut_index(text)
    if cut is not None and cut >= 6:
        return " ".join(text.split()[:cut])
    return text


def is_hallucinated_repetition(text: str) -> bool:
    """Detect extreme Whisper silence-hallucination repetition loops."""
    tokens = [t.lower() for t in re.findall(r"\b\w+\b", text)]
    n_tok = len(tokens)
    if n_tok < 20:
        return False

    if len(set(tokens)) / n_tok < 0.15 and n_tok >= 30:
        return True

    for n in range(1, 7):
        if n_tok < n * 6:
            continue
        streak = 1
        prev_gram = tuple(tokens[:n])
        i = n
        while i + n <= n_tok:
            gram = tuple(tokens[i : i + n])
            if gram == prev_gram:
                streak += 1
                threshold = 8 if n == 1 else 6
                if streak >= threshold:
                    return True
            else:
                prev_gram = gram
                streak = 1
            i += n
    return False


def _norm_token(tok: str) -> str:
    """Lowercase and strip edge punctuation for difflib word alignment."""
    return _PUNCT_STRIP_RE.sub("", tok.lower())


def _expand_segment_tokens(raw_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Expand multi-word segment entries into proportional per-word timings."""
    if not any(" " in str(w.get("w") or "") for w in raw_words):
        return raw_words
    expanded: list[dict[str, Any]] = []
    for entry in raw_words:
        text = str(entry.get("w") or "").strip()
        if not text:
            continue
        s = float(entry.get("s", 0.0))
        e = max(s, float(entry.get("e", s)))
        parts = text.split()
        if len(parts) <= 1:
            expanded.append({"w": text, "s": s, "e": e})
            continue
        weights = [max(1, len(p)) for p in parts]
        total_weight = sum(weights)
        dur = e - s
        cur_s = s
        for part, wt in zip(parts, weights, strict=True):
            frac = wt / total_weight
            cur_e = round(cur_s + dur * frac, 3)
            expanded.append({"w": part, "s": round(cur_s, 3), "e": max(round(cur_s, 3), cur_e)})
            cur_s = cur_e
    return expanded


def align_cleaned_words(raw_words: list[dict[str, Any]], cleaned_text: str) -> list[dict[str, Any]]:
    """Align timestamps from raw_words onto cleaned_text via difflib.SequenceMatcher."""
    cleaned_tokens = cleaned_text.split()
    if not raw_words or not cleaned_tokens:
        return []

    expanded_raw = _expand_segment_tokens(raw_words)
    raw_norm = [_norm_token(w["w"]) for w in expanded_raw]
    clean_norm = [_norm_token(t) for t in cleaned_tokens]

    matcher = difflib.SequenceMatcher(None, raw_norm, clean_norm, autojunk=False)
    aligned: list[dict[str, Any]] = [{"w": tok, "s": 0.0, "e": 0.0} for tok in cleaned_tokens]

    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            for offset in range(j2 - j1):
                rw = expanded_raw[i1 + offset]
                aligned[j1 + offset]["s"] = rw["s"]
                aligned[j1 + offset]["e"] = rw["e"]
        elif tag in ("replace", "insert") and j2 > j1:
            if i1 > 0:
                span_start = expanded_raw[i1 - 1]["e"]
            elif i1 < len(expanded_raw):
                span_start = expanded_raw[i1]["s"]
            else:
                span_start = 0.0

            if i2 < len(expanded_raw):
                span_end = expanded_raw[i2]["s"]
            elif i2 > 0:
                span_end = expanded_raw[i2 - 1]["e"]
            else:
                span_end = span_start

            span_end = max(span_start, span_end)
            count = j2 - j1
            step = (span_end - span_start) / count if count > 0 else 0.0
            for k in range(count):
                ws = span_start + k * step
                we = span_start + (k + 1) * step
                aligned[j1 + k]["s"] = ws
                aligned[j1 + k]["e"] = max(ws, we)

    prev_s = 0.0
    for item in aligned:
        s = round(max(prev_s, item["s"]), 3)
        e = round(max(s, item["e"]), 3)
        prev_s = s
        item["s"] = s
        item["e"] = e
    return aligned


def _is_sentence_end(token: str) -> bool:
    """Return True if token ends a sentence after stripping closing quotes/brackets."""
    stripped = token.rstrip("\"'”’)]}")
    return stripped.endswith((".", "!", "?", "。", "！", "？"))


def _split_text_for_cleanup(raw_text: str, raw_words: list[dict[str, Any]] | None) -> list[str]:
    """Split long transcripts (> ~1200 words) on pause or sentence boundaries, with a hard cap."""
    words_list = raw_text.split()
    if len(words_list) <= _CHUNK_WORD_LIMIT:
        return [raw_text]

    if raw_words and len(raw_words) > _CHUNK_WORD_LIMIT:
        chunks: list[str] = []
        current: list[str] = []
        for idx, tok in enumerate(raw_words):
            current.append(tok["w"])
            gap = raw_words[idx + 1]["s"] - tok["e"] if idx + 1 < len(raw_words) else 0.0
            if len(current) >= _CHUNK_WORD_LIMIT or (
                len(current) >= _CHUNK_TARGET_WORDS and (gap >= 0.8 or _is_sentence_end(tok["w"]))
            ):
                chunks.append(" ".join(current))
                current = []
        if current:
            chunks.append(" ".join(current))
        if chunks:
            return chunks

    chunks = []
    cur: list[str] = []
    for w in words_list:
        cur.append(w)
        if len(cur) >= _CHUNK_WORD_LIMIT or (
            len(cur) >= _CHUNK_TARGET_WORDS and _is_sentence_end(w)
        ):
            chunks.append(" ".join(cur))
            cur = []
    if cur:
        chunks.append(" ".join(cur))
    return chunks


def _request_llm_completion(
    endpoint: str,
    api_key: str,
    model: str,
    timeout: int,
    system_prompt: str,
    user_content: str,
) -> str:
    """Execute a single /v1/chat/completions request and return stripped assistant text."""
    payload = json.dumps(
        {
            "model": model.strip(),
            "temperature": 0.2,
            "top_p": 0.85,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
        }
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with _open_no_redirect(req, timeout) as resp:
            resp_body = resp.read(_MAX_HTTP_RESPONSE_BYTES).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = e.read(65536).decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise TranscriptionError(
            f"Summary LLM returned HTTP {e.code}: {detail}",
            is_connection_error=(e.code >= 500 or e.code in (401, 403, 404)),
        ) from e
    except (urllib.error.URLError, http.client.HTTPException, OSError, TimeoutError) as e:
        raise TranscriptionError(
            _format_connection_error(endpoint, e), is_connection_error=True
        ) from e

    try:
        data = json.loads(resp_body)
        raw_content = data["choices"][0]["message"]["content"]
        if not isinstance(raw_content, str):
            raise TypeError("message content is not a string")
        content = raw_content.strip()
    except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
        raise TranscriptionError(f"Unexpected response from summary LLM: {e}") from e

    return _THINK_TAG_RE.sub("", content).strip()


def call_llm_cleanup(
    raw_text: str,
    llm_url: str,
    api_key: str,
    model: str,
    timeout: int,
    raw_words: list[dict[str, Any]] | None = None,
) -> str:
    """Summarize a voice message transcript via OpenAI-compatible /v1/chat/completions."""
    if not raw_text.strip():
        return ""
    err = validate_endpoint_url(llm_url)
    if err:
        raise TranscriptionError(err)
    if not model.strip():
        raise TranscriptionError("Summary LLM model name is required")
    endpoint = resolve_llm_endpoint(llm_url)

    system_prompt = (
        "You summarize speech-to-text voice message transcripts. "
        "Write a clear, concise summary in the exact same language as the input. "
        "Condense and paraphrase rather than repeating the transcript verbatim. "
        "Capture the key points, decisions, questions, and action items. "
        "Use 1-3 concise sentences, or brief '- ' bullet points when there are multiple distinct topics. "
        "Preserve names, numbers, dates, and technical terms accurately. "
        "Do NOT add any preamble, meta-commentary, or fabricated details. "
        "Return ONLY the summary."
    )
    synthesis_prompt = (
        "Combine these partial voice message summaries into one concise, cohesive summary "
        "in the exact same language. Preserve key points, decisions, and action items "
        "without repetition or preamble. Return ONLY the summary."
    )

    chunks = _split_text_for_cleanup(raw_text, raw_words)
    summary_parts = [
        _request_llm_completion(endpoint, api_key, model, timeout, system_prompt, chunk)
        for chunk in chunks
    ]
    non_empty_parts = [p for p in summary_parts if p]

    if len(non_empty_parts) > 1:
        combined = "\n\n".join(non_empty_parts)
        cleaned = _request_llm_completion(
            endpoint, api_key, model, timeout, synthesis_prompt, combined
        )
    else:
        cleaned = non_empty_parts[0] if non_empty_parts else ""

    if not cleaned:
        raise TranscriptionError("Summary LLM returned empty output")
    if len(raw_text) >= MIN_SUMMARY_CHARS:
        ratio = len(cleaned) / len(raw_text)
        if ratio > 1.25:
            raise TranscriptionError(
                f"Summary output rejected by length-ratio guard ({ratio:.0%} of original)"
            )
    return cleaned
