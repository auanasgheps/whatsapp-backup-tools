"""STT word-token normalization, BPE subword merging, and response parsing."""

from __future__ import annotations

import re
from typing import Any

_CONTRACTION_SUFFIXES = frozenset({"'s", "'t", "'re", "'ve", "'ll", "'d", "'m", "n't"})
_ELISION_PREFIXES = frozenset({"l'", "d'", "qu'", "j'", "m'", "t'", "s'", "c'", "n'", "un'"})
_PUNCT_STRIP_RE = re.compile(r"^[^\w]+|[^\w]+$", re.UNICODE)
_MAX_SUBWORD_MERGE = 12
_RESYNC_WINDOW = 6
_MAX_ALIGN_WORD_LEN = 40


def normalize_words(raw_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize word tokens, merge split contractions, and enforce monotonic bounds."""
    merged: list[dict[str, Any]] = []
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        w = str(item.get("w") if "w" in item else item.get("word", "")).strip()
        if not w:
            continue
        raw_s = item.get("s") if "s" in item else item.get("start")
        raw_e = item.get("e") if "e" in item else item.get("end")
        try:
            s = max(0.0, float(raw_s if raw_s is not None else 0.0))
            e = max(s, float(raw_e if raw_e is not None else s))
        except (ValueError, TypeError):
            continue
        w_norm = w.replace("\u2019", "'").lower()
        prev_elision = (
            bool(merged) and merged[-1]["w"].replace("\u2019", "'").lower() in _ELISION_PREFIXES
        )
        if merged and (
            prev_elision
            or w_norm in _CONTRACTION_SUFFIXES
            or (w_norm.startswith("'") and len(w_norm) <= 4)
            or w in {".", ",", "!", "?", ";", ":"}
        ):
            merged[-1]["w"] = merged[-1]["w"] + w
            merged[-1]["e"] = max(merged[-1]["e"], e)
        else:
            merged.append({"w": w, "s": s, "e": e})

    prev_s = 0.0
    out: list[dict[str, Any]] = []
    for tok in merged:
        s = round(max(prev_s, tok["s"]), 3)
        e = round(max(s, tok["e"]), 3)
        prev_s = s
        out.append({"w": tok["w"], "s": s, "e": e})
    return out


def _extract_word_tokens(raw_words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Extract stripped word tokens alongside leading-whitespace flags and numeric bounds."""
    tokens: list[dict[str, Any]] = []
    for item in raw_words:
        if not isinstance(item, dict):
            continue
        raw_str = str(item.get("w") if "w" in item else item.get("word", ""))
        w = raw_str.strip()
        if not w:
            continue
        raw_s = item.get("s") if "s" in item else item.get("start")
        raw_e = item.get("e") if "e" in item else item.get("end")
        try:
            s = max(0.0, float(raw_s if raw_s is not None else 0.0))
            e = max(s, float(raw_e if raw_e is not None else s))
        except (ValueError, TypeError):
            continue
        tokens.append({"w": w, "s": s, "e": e, "lead_ws": raw_str != raw_str.lstrip()})
    return tokens


def _has_leading_space_boundaries(tokens: list[dict[str, Any]]) -> bool:
    """Return True when tokens after index 0 mix leading-space starts and bare continuations."""
    if len(tokens) < 2:
        return False
    tail = tokens[1:]
    return any(t["lead_ws"] for t in tail) and any(not t["lead_ws"] for t in tail)


def _merge_by_leading_space(tokens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge continuation tokens lacking leading whitespace into the preceding word."""
    if not tokens:
        return []
    merged: list[dict[str, Any]] = [{"w": tokens[0]["w"], "s": tokens[0]["s"], "e": tokens[0]["e"]}]
    for tok in tokens[1:]:
        if not tok["lead_ws"]:
            merged[-1]["w"] += tok["w"]
            merged[-1]["e"] = max(merged[-1]["e"], tok["e"])
        else:
            merged.append({"w": tok["w"], "s": tok["s"], "e": tok["e"]})
    return merged


def _compare_token_key(text: str) -> str:
    """Normalize curly apostrophes and casing for subword alignment."""
    return text.replace("\u2019", "'").lower()


def _strip_edge_punct(text: str) -> str:
    """Strip leading and trailing punctuation characters from a token."""
    return _PUNCT_STRIP_RE.sub("", text)


def _match_subword_span(tokens: list[dict[str, Any]], start_idx: int, target: str) -> int | None:
    """Return token count >= 1 starting at start_idx that reconstructs target, or None."""
    if start_idx >= len(tokens) or len(target) > _MAX_ALIGN_WORD_LEN:
        return None
    if " " in tokens[start_idx]["w"]:
        return None

    target_key = _compare_token_key(target)
    target_bare = _strip_edge_punct(target_key)
    combined_key = ""
    limit = min(_MAX_SUBWORD_MERGE, len(tokens) - start_idx)

    for k in range(1, limit + 1):
        piece = tokens[start_idx + k - 1]["w"]
        if k > 1 and " " in piece:
            break
        combined_key += _compare_token_key(piece)
        if combined_key == target_key:
            return k

        combined_bare = _strip_edge_punct(combined_key)
        if target_bare and combined_bare == target_bare:
            if start_idx + k < len(tokens):
                next_key = _compare_token_key(tokens[start_idx + k]["w"])
                if target_key.startswith(combined_key + next_key):
                    continue
            return k

        is_exact_prefix = target_key.startswith(combined_key)
        is_bare_prefix = bool(target_bare) and target_bare.startswith(combined_bare)
        if not is_exact_prefix and not is_bare_prefix:
            break

    return None


def _find_resync_offsets(
    tokens: list[dict[str, Any]],
    tok_idx: int,
    target_words: list[str],
    word_idx: int,
) -> tuple[int, int] | None:
    """Find smallest (di, dj) within _RESYNC_WINDOW where tokens and target_words realign."""
    max_di = min(_RESYNC_WINDOW, len(tokens) - tok_idx - 1)
    max_dj = min(_RESYNC_WINDOW, len(target_words) - word_idx - 1)
    if max_di < 0 or max_dj < 0:
        return None
    for dist in range(1, max_di + max_dj + 1):
        for di in range(0, min(dist, max_di) + 1):
            dj = dist - di
            if dj > max_dj:
                continue
            if _match_subword_span(tokens, tok_idx + di, target_words[word_idx + dj]) is not None:
                return di, dj
    return None


def _merge_subword_tokens(raw_words: list[dict[str, Any]], raw_text: str) -> list[dict[str, Any]]:
    """Reconstruct whole words from BPE subword tokens using raw_text or leading spaces."""
    tokens = _extract_word_tokens(raw_words)
    if not tokens:
        return []

    use_lead_ws = _has_leading_space_boundaries(tokens)
    target_words = raw_text.split() if raw_text else []
    if not target_words:
        if use_lead_ws:
            return _merge_by_leading_space(tokens)
        return [{"w": t["w"], "s": t["s"], "e": t["e"]} for t in tokens]

    merged: list[dict[str, Any]] = []
    i = 0
    j = 0
    while i < len(tokens) and j < len(target_words):
        tok = tokens[i]
        if " " in tok["w"]:
            parts = tok["w"].split()
            if j + len(parts) <= len(target_words) and [
                _strip_edge_punct(_compare_token_key(p)) for p in parts
            ] == [
                _strip_edge_punct(_compare_token_key(tw)) for tw in target_words[j : j + len(parts)]
            ]:
                merged.append({"w": tok["w"], "s": tok["s"], "e": tok["e"]})
                i += 1
                j += len(parts)
                continue

        span = _match_subword_span(tokens, i, target_words[j])
        if span is not None:
            group = tokens[i : i + span]
            merged.append(
                {
                    "w": "".join(g["w"] for g in group),
                    "s": group[0]["s"],
                    "e": group[-1]["e"],
                }
            )
            i += span
            j += 1
            continue

        resync = _find_resync_offsets(tokens, i, target_words, j)
        if resync is not None:
            di, dj = resync
            if di > 0:
                skipped = tokens[i : i + di]
                if use_lead_ws:
                    merged.extend(_merge_by_leading_space(skipped))
                else:
                    merged.extend({"w": t["w"], "s": t["s"], "e": t["e"]} for t in skipped)
            i += di
            j += dj
            continue

        merged.append({"w": tok["w"], "s": tok["s"], "e": tok["e"]})
        i += 1
        j += 1

    if i < len(tokens):
        tail = tokens[i:]
        if use_lead_ws:
            merged.extend(_merge_by_leading_space(tail))
        else:
            merged.extend({"w": t["w"], "s": t["s"], "e": t["e"]} for t in tail)

    return merged


def _finalize_word_tokens(
    raw_items: list[dict[str, Any]], raw_text: str
) -> tuple[str, list[dict[str, Any]], str] | None:
    """Merge subword tokens, normalize contractions/bounds, and synthesize text if missing."""
    merged = _merge_subword_tokens(raw_items, raw_text)
    words = normalize_words(merged)
    if not words:
        return None
    final_text = raw_text or " ".join(w["w"] for w in words)
    return final_text, words, "word"


def parse_stt_response(payload: dict[str, Any]) -> tuple[str, list[dict[str, Any]], str]:
    """Parse OpenAI verbose_json / whisper.cpp STT response into (text, words, timing_kind)."""
    raw_text = str(payload.get("text") or "").strip()

    # 1. Top-level words
    top_words = payload.get("words")
    if isinstance(top_words, list) and top_words:
        result = _finalize_word_tokens(top_words, raw_text)
        if result is not None:
            return result

    # 2. Nested segments[*].words
    segments = payload.get("segments")
    if isinstance(segments, list) and segments:
        nested: list[dict[str, Any]] = []
        for seg in segments:
            if isinstance(seg, dict) and isinstance(seg.get("words"), list):
                nested.extend(seg["words"])
        if nested:
            result = _finalize_word_tokens(nested, raw_text)
            if result is not None:
                return result

        # 3. Segment-level fallback
        seg_words: list[dict[str, Any]] = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            seg_text = str(seg.get("text") or "").strip()
            if not seg_text:
                continue
            try:
                s = max(0.0, float(seg.get("start", 0.0)))
                e = max(s, float(seg.get("end", s)))
            except (ValueError, TypeError):
                continue
            seg_words.append({"w": seg_text, "s": s, "e": e})
        if seg_words:
            norm_segs = normalize_words(seg_words)
            if not raw_text:
                raw_text = " ".join(w["w"] for w in norm_segs)
            return raw_text, norm_segs, "segment"

    return raw_text, [], "none"
