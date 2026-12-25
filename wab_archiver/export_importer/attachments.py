"""Localized attachment, omitted-media, and chat-title recognition for WhatsApp exports."""

from __future__ import annotations

import functools
import json
import os
import re
from dataclasses import dataclass

from shared.db import classify_media_type

_LOCALES_PATH = os.path.join(os.path.dirname(__file__), "export_locales.json")

_BIDI_TRANSLATION = str.maketrans(
    {
        "\u200e": None,  # LRM
        "\u200f": None,  # RLM
        "\u202a": None,  # LRE
        "\u202b": None,  # RLE
        "\u202c": None,  # PDF
        "\u202d": None,  # LRO
        "\u202e": None,  # RLO
        "\u2066": None,  # LRI
        "\u2067": None,  # RLI
        "\u2068": None,  # FSI
        "\u2069": None,  # PDI
        "\ufeff": None,  # BOM
        "\u00a0": " ",  # NBSP
        "\u202f": " ",  # NNBSP
        "\u2007": " ",  # Figure space
        "\u2009": " ",  # Thin space
    }
)

_PLACEHOLDER_RE = re.compile(r"%(?:1\$)?[s@]")

# Maps official locale key -> (media_type, is_view_once)
_ANDROID_OMITTED_MAP: dict[str, tuple[str, int]] = {
    "omitted_media": ("document", 0),
    "omitted_video_note": ("video", 0),
    "omitted_view_once_voice": ("audio", 1),
    "omitted_view_once_text": ("text", 1),
}

_IOS_OMITTED_MAP: dict[str, tuple[str, int]] = {
    "omitted_audio": ("audio", 0),
    "omitted_contact": ("vcard", 0),
    "omitted_document": ("document", 0),
    "omitted_gif": ("gif", 0),
    "omitted_image": ("image", 0),
    "omitted_product_image": ("image", 0),
    "omitted_status": ("text", 0),
    "omitted_sticker": ("sticker", 0),
    "omitted_sticker_pack": ("sticker", 0),
    "omitted_video_note": ("video", 0),
    "omitted_video": ("video", 0),
    "omitted_view_once": ("text", 1),
}


@dataclass(frozen=True)
class AttachmentMatch:
    """Result of classifying a message body as an attached or omitted media entry."""

    filename: str | None
    caption: str
    media_type: str
    is_omitted: bool
    is_view_once: int


@dataclass(frozen=True)
class _LocaleTables:
    android_attached: tuple[re.Pattern[str], ...]
    ios_attached: tuple[re.Pattern[str], ...]
    android_chat_with: tuple[re.Pattern[str], ...]
    omitted_lookup: dict[str, tuple[str, int]]


def normalize_export_text(text: str) -> str:
    """Strip invisible bidi/BOM markers and normalize special spaces to ASCII space."""
    return text.translate(_BIDI_TRANSLATION)


def _compile_placeholder_pattern(template: str, capture_name: str) -> re.Pattern[str] | None:
    """Compile a localized template containing %s/%@/%1$s/%1$@ into an anchored regex."""
    norm = normalize_export_text(template).strip()
    match = _PLACEHOLDER_RE.search(norm)
    if match is None:
        return None
    before = re.escape(norm[: match.start()])
    after = re.escape(norm[match.end() :])
    # Allow flexible whitespace around punctuation/brackets matching real exports
    before = re.sub(r"\\ ", r"\\s*", before)
    after = re.sub(r"\\ ", r"\\s*", after)
    return re.compile(rf"^{before}(?P<{capture_name}>.+?){after}$")


@functools.lru_cache(maxsize=1)
def _load_locale_tables() -> _LocaleTables:
    with open(_LOCALES_PATH, encoding="utf-8") as f:
        data = json.load(f)

    android_attached: list[re.Pattern[str]] = []
    seen_android_att: set[str] = set()
    android_chat_with: list[re.Pattern[str]] = []
    seen_chat_with: set[str] = set()
    omitted_lookup: dict[str, tuple[str, int]] = {}

    for entries in data.get("android", {}).values():
        att = entries.get("attached")
        if att:
            norm_att = normalize_export_text(att).strip()
            if norm_att not in seen_android_att:
                seen_android_att.add(norm_att)
                pat = _compile_placeholder_pattern(norm_att, "filename")
                if pat is not None:
                    android_attached.append(pat)

        cw = entries.get("chat_with")
        if cw:
            norm_cw = normalize_export_text(cw).strip()
            if norm_cw not in seen_chat_with:
                seen_chat_with.add(norm_cw)
                pat = _compile_placeholder_pattern(norm_cw, "title")
                if pat is not None:
                    android_chat_with.append(pat)

        for key, spec in _ANDROID_OMITTED_MAP.items():
            val = entries.get(key)
            if val:
                omitted_lookup.setdefault(normalize_export_text(val).strip().casefold(), spec)

    ios_attached: list[re.Pattern[str]] = []
    seen_ios_att: set[str] = set()
    for entries in data.get("ios", {}).values():
        att = entries.get("attached")
        if att:
            norm_att = normalize_export_text(att).strip()
            if norm_att not in seen_ios_att:
                seen_ios_att.add(norm_att)
                pat = _compile_placeholder_pattern(norm_att, "filename")
                if pat is not None:
                    ios_attached.append(pat)

        for key, spec in _IOS_OMITTED_MAP.items():
            val = entries.get(key)
            if val:
                omitted_lookup.setdefault(normalize_export_text(val).strip().casefold(), spec)

    # Sort chat_with patterns longest-static-first so more specific wrappers match first
    android_chat_with.sort(key=lambda p: len(p.pattern), reverse=True)

    return _LocaleTables(
        android_attached=tuple(android_attached),
        ios_attached=tuple(ios_attached),
        android_chat_with=tuple(android_chat_with),
        omitted_lookup=omitted_lookup,
    )


def compile_extra_attached_patterns(templates: list[str]) -> list[re.Pattern[str]]:
    """Compile user-supplied --extra-attached regex or %s/%@ template patterns."""
    patterns: list[re.Pattern[str]] = []
    for raw in templates:
        cleaned = normalize_export_text(raw).strip()
        if not cleaned:
            continue
        if _PLACEHOLDER_RE.search(cleaned):
            pat = _compile_placeholder_pattern(cleaned, "filename")
            if pat is None:
                raise ValueError(f"Invalid --extra-attached template: {raw!r}")
            patterns.append(pat)
        else:
            try:
                compiled = re.compile(cleaned)
            except re.error as e:
                raise ValueError(f"Invalid --extra-attached regex {raw!r}: {e}") from e
            if compiled.groups < 1:
                raise ValueError(
                    f"--extra-attached regex must include a capture group for the filename "
                    f"(or use a %s / %@ placeholder): {raw!r}"
                )
            patterns.append(compiled)
    return patterns


def normalize_extra_markers(markers: list[str]) -> set[str]:
    """Normalize user-supplied --extra-marker strings for casefolded exact matching."""
    return {
        normalize_export_text(m).strip().casefold()
        for m in markers
        if normalize_export_text(m).strip()
    }


def strip_chat_title_prefix(stem: str) -> str:
    """Strip localized 'WhatsApp Chat with %s' wrapper from an export filename stem."""
    norm_stem = normalize_export_text(stem).strip()
    tables = _load_locale_tables()
    for pat in tables.android_chat_with:
        m = pat.match(norm_stem)
        if m:
            extracted = m.group("title").strip()
            if extracted:
                return extracted
    # Common iOS ZIP wrapper fallback
    for prefix in ("WhatsApp Chat - ", "WhatsApp Chat with "):
        if norm_stem.lower().startswith(prefix.lower()):
            extracted = norm_stem[len(prefix) :].strip()
            if extracted:
                return extracted
    return norm_stem


def _match_attached_filename(
    line: str,
    patterns: tuple[re.Pattern[str], ...] | list[re.Pattern[str]],
) -> str | None:
    for pat in patterns:
        m = pat.match(line)
        if not m:
            continue
        if "filename" in m.groupdict():
            candidate = m.group("filename").strip()
        else:
            candidate = m.group(1).strip()
        if candidate:
            return candidate
    return None


def classify_attachment_line(
    body: str,
    zip_members: set[str],
    extra_attached: list[re.Pattern[str]],
    extra_omitted: set[str],
) -> AttachmentMatch | None:
    """Classify a message body if its first line represents attached or omitted media."""
    if not body:
        return None

    lines = body.split("\n", 1)
    first_raw = lines[0]
    caption = lines[1] if len(lines) > 1 else ""
    first_norm = normalize_export_text(first_raw).strip()
    if not first_norm:
        return None

    tables = _load_locale_tables()

    # 1. User-supplied --extra-attached patterns take highest priority
    extra_fn = _match_attached_filename(first_norm, extra_attached)
    if extra_fn is not None:
        return AttachmentMatch(
            filename=extra_fn,
            caption=caption,
            media_type=classify_media_type(extra_fn, None),
            is_omitted=False,
            is_view_once=0,
        )

    # 2. Official Android/iOS attached patterns
    for pat_group in (tables.ios_attached, tables.android_attached):
        fn = _match_attached_filename(first_norm, pat_group)
        if fn is not None:
            return AttachmentMatch(
                filename=fn,
                caption=caption,
                media_type=classify_media_type(fn, None),
                is_omitted=False,
                is_view_once=0,
            )

    # 3. Language-agnostic exact ZIP member fallback
    if first_norm in zip_members:
        return AttachmentMatch(
            filename=first_norm,
            caption=caption,
            media_type=classify_media_type(first_norm, None),
            is_omitted=False,
            is_view_once=0,
        )

    # 4. Omitted-media markers (official tables + user --extra-marker)
    folded = first_norm.casefold()
    if folded in extra_omitted:
        return AttachmentMatch(
            filename=None,
            caption=caption,
            media_type="document",
            is_omitted=True,
            is_view_once=0,
        )
    omitted_spec = tables.omitted_lookup.get(folded)
    if omitted_spec is not None:
        media_type, is_view_once = omitted_spec
        return AttachmentMatch(
            filename=None,
            caption=caption,
            media_type=media_type,
            is_omitted=True,
            is_view_once=is_view_once,
        )

    return None
