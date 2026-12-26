"""Localized attachment, omitted-media, and chat-title recognition for WhatsApp exports."""

from __future__ import annotations

import functools
import json
import os
import re
from dataclasses import dataclass
from typing import Any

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
    "omitted_media": ("omitted", 0),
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


_DELETED_KEYS: dict[str, str] = {
    "deleted_other": "other",
    "deleted_me": "me",
    "deleted_admin": "admin",
}

# Maps official locale key -> (is_video, is_group, outcome).
# Register video keys before voice keys so duplicate upstream strings prefer video.
_CALL_KEYS: dict[str, tuple[bool, bool, str]] = {
    "call_missed_group_video": (True, True, "missed"),
    "call_missed_group_voice": (False, True, "missed"),
    "call_missed_video": (True, False, "missed"),
    "call_missed_voice": (False, False, "missed"),
    "call_canceled_group_video": (True, True, "canceled"),
    "call_canceled_group_voice": (False, True, "canceled"),
    "call_canceled_video": (True, False, "canceled"),
    "call_canceled_voice": (False, False, "canceled"),
    "call_canceled": (False, False, "canceled"),
    "call_silenced_video": (True, False, "silenced"),
    "call_silenced_voice": (False, False, "silenced"),
    "call_silenced_group": (False, True, "silenced"),
    "call_blocked_video": (True, False, "blocked"),
    "call_blocked_voice": (False, False, "blocked"),
    "call_declined": (False, False, "declined"),
    "call_no_answer": (False, False, "no_answer"),
}

_SYSTEM_EVENT_KEYS: tuple[str, ...] = (
    "sys_group_created_other",
    "sys_group_created_me",
    "sys_group_icon_changed_other",
    "sys_group_icon_changed_me",
    "sys_group_icon_removed_other",
    "sys_group_icon_removed_me",
    "sys_group_added_other_to_you",
    "sys_group_added_you",
    "sys_group_added_other",
    "sys_group_removed_you",
    "sys_group_removed_other",
    "sys_group_you_removed",
    "sys_group_you_left",
    "sys_group_desc_changed_other",
    "sys_disappearing_on_other",
    "sys_disappearing_off_other",
    "sys_disappearing_off_me",
    "sys_business_chat",
    "sys_business_to_standard",
    "sys_security_code_changed",
)

_MULTI_PLACEHOLDER_RE = re.compile(r"%(?:\d+\$)?[s@]")


@dataclass(frozen=True)
class AttachmentMatch:
    """Result of classifying a message body as an attached or omitted media entry."""

    filename: str | None
    caption: str
    media_type: str
    is_omitted: bool
    is_view_once: int


@dataclass(frozen=True)
class LocationMatch:
    """Parsed coordinates and maps URL from an exported shared-location message."""

    latitude: float
    longitude: float
    location_url: str


@dataclass(frozen=True)
class PollMatch:
    """Parsed question and vote-counted options from an exported poll message."""

    question: str
    options: list[dict[str, Any]]
    total_votes: int


@dataclass(frozen=True)
class CallMatch:
    """Parsed call outcome and metadata from an exported WhatsApp call notice."""

    is_video: bool
    is_group: bool
    outcome: str
    label: str
    detail: str


@dataclass(frozen=True)
class _LocaleTables:
    android_attached: tuple[re.Pattern[str], ...]
    ios_attached: tuple[re.Pattern[str], ...]
    android_chat_with: tuple[re.Pattern[str], ...]
    omitted_lookup: dict[str, tuple[str, int]]
    edited_markers: frozenset[str]
    edited_markers_sorted: tuple[str, ...]
    deleted_lookup: dict[str, str]
    call_lookup: dict[str, tuple[bool, bool, str]]
    call_lookup_exact: dict[str, tuple[bool, bool, str]]
    system_event_patterns: tuple[re.Pattern[str], ...]
    e2e_notices: frozenset[str]
    poll_headers: frozenset[str]
    poll_options: frozenset[str]
    location_prefixes: frozenset[str]


_MAPS_COORD_URL_RE = re.compile(
    r"^(https?://maps\.google\.com/\?q=(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)(?:&[^\s]*)?)$"
)
_POLL_VOTE_SUFFIX_RE = re.compile(r"\((\d+)\s+[^)]+\)\s*$")


def _normalize_label_prefix(raw: str) -> str:
    """Normalize a localized colon-terminated label prefix (e.g. 'SONDAGE  :' -> 'sondage')."""
    return re.sub(r"\s*:\s*$", "", normalize_export_text(raw).strip()).casefold()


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


def _compile_system_event_pattern(template: str) -> re.Pattern[str] | None:
    """Compile a localized system-event template (0+ placeholders) into an anchored regex."""
    norm = normalize_export_text(template).strip()
    if not norm:
        return None
    parts: list[str] = []
    last = 0
    for match in _MULTI_PLACEHOLDER_RE.finditer(norm):
        lit = re.escape(norm[last : match.start()])
        lit = re.sub(r"\\ ", r"\\s+", lit)
        parts.append(lit)
        parts.append(r".+?")
        last = match.end()
    tail = re.escape(norm[last:])
    tail = re.sub(r"\\ ", r"\\s+", tail)
    # Accept periods either inside or outside closing curly quotes (US vs other locales)
    tail = tail.replace(r"\.”", r"(?:\.”|”\.)")
    parts.append(tail)
    return re.compile(rf"^{''.join(parts)}$", re.IGNORECASE)


def _register_shared_locale_entries(
    entries: dict[str, Any],
    deleted_lookup: dict[str, str],
    call_lookup: dict[str, tuple[bool, bool, str]],
    call_lookup_exact: dict[str, tuple[bool, bool, str]],
    system_event_patterns: list[re.Pattern[str]],
    seen_sys_templates: set[str],
    e2e_notices: set[str],
    poll_headers: set[str],
    poll_options: set[str],
    location_prefixes: set[str],
) -> None:
    """Populate cross-platform lookup tables shared between Android and iOS locales."""
    for dkey, dk_role in _DELETED_KEYS.items():
        dval = entries.get(dkey)
        if dval:
            norm_d = normalize_export_text(dval).strip().casefold().rstrip(".")
            if norm_d:
                deleted_lookup.setdefault(norm_d, dk_role)

    for ckey, cspec in _CALL_KEYS.items():
        cval = entries.get(ckey)
        if cval:
            norm_c = normalize_export_text(cval).strip().rstrip(".")
            if norm_c:
                call_lookup_exact.setdefault(norm_c, cspec)
                call_lookup.setdefault(norm_c.casefold(), cspec)

    for skey in _SYSTEM_EVENT_KEYS:
        sval = entries.get(skey)
        if sval:
            norm_s = normalize_export_text(sval).strip()
            if norm_s and norm_s not in seen_sys_templates:
                seen_sys_templates.add(norm_s)
                spat = _compile_system_event_pattern(norm_s)
                if spat is not None:
                    system_event_patterns.append(spat)

    e2e = entries.get("e2e_notice")
    if e2e:
        norm_e2e = normalize_export_text(e2e).strip().casefold()
        if norm_e2e:
            e2e_notices.add(norm_e2e)

    if entries.get("poll_header"):
        poll_headers.add(_normalize_label_prefix(entries["poll_header"]))
    if entries.get("poll_option"):
        poll_options.add(_normalize_label_prefix(entries["poll_option"]))
    if entries.get("location_prefix"):
        location_prefixes.add(_normalize_label_prefix(entries["location_prefix"]))


@functools.lru_cache(maxsize=1)
def _load_locale_tables() -> _LocaleTables:
    with open(_LOCALES_PATH, encoding="utf-8") as f:
        data = json.load(f)

    android_attached: list[re.Pattern[str]] = []
    seen_android_att: set[str] = set()
    android_chat_with: list[re.Pattern[str]] = []
    seen_chat_with: set[str] = set()
    omitted_lookup: dict[str, tuple[str, int]] = {}
    edited_markers: set[str] = set()
    deleted_lookup: dict[str, str] = {}
    call_lookup: dict[str, tuple[bool, bool, str]] = {}
    call_lookup_exact: dict[str, tuple[bool, bool, str]] = {}
    system_event_patterns: list[re.Pattern[str]] = []
    seen_sys_templates: set[str] = set()
    e2e_notices: set[str] = set()
    poll_headers: set[str] = set()
    poll_options: set[str] = set()
    location_prefixes: set[str] = set()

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

        ed = entries.get("edited_message")
        if ed:
            norm_ed = normalize_export_text(ed).strip().casefold()
            if norm_ed:
                edited_markers.add(norm_ed)

        _register_shared_locale_entries(
            entries,
            deleted_lookup,
            call_lookup,
            call_lookup_exact,
            system_event_patterns,
            seen_sys_templates,
            e2e_notices,
            poll_headers,
            poll_options,
            location_prefixes,
        )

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

        ed = entries.get("edited_message")
        if ed:
            norm_ed = normalize_export_text(ed).strip().casefold()
            if norm_ed:
                edited_markers.add(norm_ed)

        _register_shared_locale_entries(
            entries,
            deleted_lookup,
            call_lookup,
            call_lookup_exact,
            system_event_patterns,
            seen_sys_templates,
            e2e_notices,
            poll_headers,
            poll_options,
            location_prefixes,
        )

        for key, spec in _IOS_OMITTED_MAP.items():
            val = entries.get(key)
            if val:
                omitted_lookup.setdefault(normalize_export_text(val).strip().casefold(), spec)

    # Sort chat_with patterns longest-static-first so more specific wrappers match first
    android_chat_with.sort(key=lambda p: len(p.pattern), reverse=True)
    edited_sorted = tuple(sorted(edited_markers, key=len, reverse=True))

    return _LocaleTables(
        android_attached=tuple(android_attached),
        ios_attached=tuple(ios_attached),
        android_chat_with=tuple(android_chat_with),
        omitted_lookup=omitted_lookup,
        edited_markers=frozenset(edited_markers),
        edited_markers_sorted=edited_sorted,
        deleted_lookup=deleted_lookup,
        call_lookup=call_lookup,
        call_lookup_exact=call_lookup_exact,
        system_event_patterns=tuple(system_event_patterns),
        e2e_notices=frozenset(e2e_notices),
        poll_headers=frozenset(poll_headers),
        poll_options=frozenset(poll_options),
        location_prefixes=frozenset(location_prefixes),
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


def strip_edited_marker(body: str) -> tuple[str, int]:
    """Strip a localized '<This message was edited>' suffix and return (cleaned_body, is_edited)."""
    if not body or "<" not in body:
        return body, 0

    tables = _load_locale_tables()
    norm_full = normalize_export_text(body)
    stripped_tail = norm_full.rstrip()
    folded_tail = stripped_tail.casefold()

    for marker in tables.edited_markers_sorted:
        if not folded_tail.endswith(marker):
            continue
        cut = len(stripped_tail) - len(marker)
        # Ensure marker stands alone, follows whitespace/newline, or closes an export suffix cleanly
        if cut == 0 or stripped_tail[cut - 1].isspace():
            # Trim matching tail from the original body while preserving untouched interior formatting
            # Locate the start of the marker in the raw body from the right
            raw_rstripped = body.rstrip()
            raw_cut = _find_normalized_suffix_start(raw_rstripped, marker)
            if raw_cut is not None:
                cleaned = raw_rstripped[:raw_cut].rstrip()
                return cleaned, 1
            return stripped_tail[:cut].rstrip(), 1

    return body, 0


def _find_normalized_suffix_start(text: str, folded_marker: str) -> int | None:
    """Return index in text where the normalized trailing marker begins."""
    matched: list[str] = []
    matched_len = 0
    target_len = len(folded_marker)
    idx = len(text)
    while idx > 0 and matched_len < target_len:
        idx -= 1
        norm_ch = normalize_export_text(text[idx]).casefold()
        if not norm_ch:
            continue
        matched.append(norm_ch)
        matched_len += len(norm_ch)
    if "".join(reversed(matched)) == folded_marker:
        return idx
    return None


def classify_deleted_message(body: str) -> str | None:
    """Return 'other', 'me', or 'admin' if body matches a localized deleted-message notice."""
    if not body:
        return None
    norm = normalize_export_text(body).strip().casefold().rstrip(".")
    if not norm:
        return None
    return _load_locale_tables().deleted_lookup.get(norm)


def is_e2e_notice(body: str) -> bool:
    """Return True if body matches an official localized end-to-end encryption banner."""
    if not body:
        return False
    norm = normalize_export_text(body).strip().casefold()
    return norm in _load_locale_tables().e2e_notices


def classify_call_message(body: str) -> CallMatch | None:
    """Return a CallMatch if body represents an exported voice/video call notice."""
    if not body:
        return None
    norm = normalize_export_text(body).strip()
    if not norm or "\n" in norm:
        return None

    tables = _load_locale_tables()
    has_lrm = body.lstrip().startswith("\u200e")

    # Bare labels match case-sensitively so lowercase user text (e.g. 'nessuna risposta')
    # is never misclassified as a call notice.
    exact_key = norm.rstrip(".")
    spec = tables.call_lookup_exact.get(exact_key)
    if spec is None and has_lrm:
        spec = tables.call_lookup.get(exact_key.casefold())
    if spec is not None:
        is_video, is_group, outcome = spec
        return CallMatch(
            is_video=is_video,
            is_group=is_group,
            outcome=outcome,
            label=norm,
            detail="",
        )

    # iOS call format appends duration / participant metadata after '. ' or ' • '
    if has_lrm or " • " in norm:
        for sep in (". ", " • "):
            sep_idx = norm.find(sep)
            if sep_idx <= 0:
                continue
            head = norm[:sep_idx].strip()
            detail = norm[sep_idx + len(sep) :].strip()
            spec = tables.call_lookup.get(head.casefold().rstrip("."))
            if spec is not None:
                is_video, is_group, outcome = spec
                return CallMatch(
                    is_video=is_video,
                    is_group=is_group,
                    outcome=outcome,
                    label=head,
                    detail=detail,
                )

    return None


def is_system_event_message(body: str) -> bool:
    """Return True if body matches an official localized WhatsApp system event template."""
    if not body:
        return False
    if is_e2e_notice(body):
        return True
    norm = normalize_export_text(body).strip()
    if not norm or "\n" in norm:
        return False
    for pat in _load_locale_tables().system_event_patterns:
        if pat.match(norm):
            return True
    return False


def classify_location(body: str) -> LocationMatch | None:
    """Parse a localized WhatsApp exported shared-location message into coordinates and URL."""
    if not body or "maps.google.com" not in body:
        return None
    norm = normalize_export_text(body).strip()
    if "\n" in norm:
        return None

    tables = _load_locale_tables()
    url_part = norm
    if not norm.startswith(("http://", "https://")):
        colon_idx = norm.find(":")
        if colon_idx <= 0:
            return None
        prefix = _normalize_label_prefix(norm[:colon_idx])
        if prefix not in tables.location_prefixes:
            return None
        url_part = norm[colon_idx + 1 :].strip()

    m = _MAPS_COORD_URL_RE.match(url_part)
    if m is None:
        return None
    lat = float(m.group(2))
    lon = float(m.group(3))
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None
    return LocationMatch(latitude=lat, longitude=lon, location_url=m.group(1))


def classify_poll(body: str) -> PollMatch | None:
    """Parse a localized WhatsApp exported poll message into question and vote-counted options."""
    if not body or ":" not in body:
        return None
    lines = [
        cleaned for raw_ln in body.split("\n") if (cleaned := normalize_export_text(raw_ln).strip())
    ]
    if len(lines) < 3:
        return None

    tables = _load_locale_tables()
    hdr = lines[0]
    if not hdr.endswith(":"):
        return None
    if _normalize_label_prefix(hdr) not in tables.poll_headers:
        return None

    question = lines[1]
    options: list[dict[str, Any]] = []
    for idx, opt_line in enumerate(lines[2:], 1):
        colon_idx = opt_line.find(":")
        if colon_idx <= 0:
            return None
        prefix = _normalize_label_prefix(opt_line[:colon_idx])
        if prefix not in tables.poll_options:
            return None
        rhs = opt_line[colon_idx + 1 :].strip()
        vote_count = 0
        vm = _POLL_VOTE_SUFFIX_RE.search(rhs)
        if vm is not None:
            vote_count = int(vm.group(1))
            rhs = rhs[: vm.start()].strip()
        options.append(
            {
                "id": idx,
                "name": rhs,
                "vote_count": vote_count,
                "user_selected": False,
            }
        )

    if not options:
        return None
    total_votes = sum(o["vote_count"] for o in options)
    return PollMatch(question=question, options=options, total_votes=total_votes)


def _match_single_marker(
    candidate: str,
    caption: str,
    zip_members: set[str],
    extra_attached: list[re.Pattern[str]],
    extra_omitted: set[str],
    tables: _LocaleTables,
) -> AttachmentMatch | None:
    """Match a single normalized marker token against attached, zip-member, and omitted tables."""
    if not candidate:
        return None

    extra_fn = _match_attached_filename(candidate, extra_attached)
    if extra_fn is not None:
        return AttachmentMatch(
            filename=extra_fn,
            caption=caption,
            media_type=classify_media_type(extra_fn, None),
            is_omitted=False,
            is_view_once=0,
        )

    for pat_group in (tables.ios_attached, tables.android_attached):
        fn = _match_attached_filename(candidate, pat_group)
        if fn is not None:
            return AttachmentMatch(
                filename=fn,
                caption=caption,
                media_type=classify_media_type(fn, None),
                is_omitted=False,
                is_view_once=0,
            )

    if candidate in zip_members:
        return AttachmentMatch(
            filename=candidate,
            caption=caption,
            media_type=classify_media_type(candidate, None),
            is_omitted=False,
            is_view_once=0,
        )

    folded = candidate.casefold()
    if folded in extra_omitted:
        return AttachmentMatch(
            filename=None,
            caption=caption,
            media_type="omitted",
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


def classify_attachment_line(
    body: str,
    zip_members: set[str],
    extra_attached: list[re.Pattern[str]],
    extra_omitted: set[str],
) -> AttachmentMatch | None:
    """Classify a message body if it represents attached or omitted media (Android or iOS)."""
    if not body:
        return None

    tables = _load_locale_tables()

    # 1. Android / standalone format: marker on first line, optional caption on following lines
    lines = body.split("\n", 1)
    first_norm = normalize_export_text(lines[0]).strip()
    caption_after = lines[1] if len(lines) > 1 else ""
    first_match = _match_single_marker(
        first_norm, caption_after, zip_members, extra_attached, extra_omitted, tables
    )
    if first_match is not None:
        return first_match

    # 2. iOS inline format: caption or document filename precedes '\u200e<marker>' at end of body
    body_rstripped = body.rstrip().rstrip("\u200e\u200f")
    lrm_idx = body_rstripped.rfind("\u200e")
    if lrm_idx >= 0:
        before_lrm = body_rstripped[:lrm_idx].lstrip("\u200e\u200f").rstrip()
        after_lrm = normalize_export_text(body_rstripped[lrm_idx + 1 :]).strip()
        tail_match = _match_single_marker(
            after_lrm, before_lrm, zip_members, extra_attached, extra_omitted, tables
        )
        if tail_match is not None:
            return tail_match

    # 3. Fallback when invisible LRM was stripped: trailing bracketed '<attached: ...>' marker
    lt_idx = body_rstripped.rfind("<")
    if lt_idx >= 0 and body_rstripped.endswith(">"):
        before_lt = body_rstripped[:lt_idx].rstrip()
        after_lt = normalize_export_text(body_rstripped[lt_idx:]).strip()
        for pat_group in (extra_attached, tables.ios_attached):
            fn = _match_attached_filename(after_lt, pat_group)
            if fn is not None:
                return AttachmentMatch(
                    filename=fn,
                    caption=before_lt,
                    media_type=classify_media_type(fn, None),
                    is_omitted=False,
                    is_view_once=0,
                )

    return None
