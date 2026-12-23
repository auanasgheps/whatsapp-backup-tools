"""Pure-Python vCard (.vcf) and CSV (.csv) contact book parser and matcher."""

from __future__ import annotations

import csv
import io
import quopri
import re
from dataclasses import dataclass

_CSV_FIELD_SIZE_LIMIT = 16 * 1024 * 1024
_VCARD_UNESCAPE_RE = re.compile(r"\\([\\;,nN])")


@dataclass(frozen=True)
class ParsedContactEntry:
    """Single normalized (name, phone_digits) pair extracted from an import file."""

    name: str
    phone_raw: str
    digits: str


def normalize_phone_digits(raw: str) -> str:
    """Return digits-only representation of a phone number."""
    return re.sub(r"\D", "", raw or "")


def _decode_text_bytes(raw_bytes: bytes) -> str:
    """Decode contact file bytes handling UTF-8/UTF-16 BOMs with cp1252/latin-1 fallback."""
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return raw_bytes[3:].decode("utf-8", errors="replace")
    if raw_bytes.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw_bytes.decode("utf-16", errors="replace")
    try:
        return raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return raw_bytes.decode("cp1252")
        except UnicodeDecodeError:
            return raw_bytes.decode("latin-1")


def _unescape_vcard_text(value: str) -> str:
    """Unescape vCard \\\\, \\;, \\,, \\n, and \\N sequences in a single pass."""

    def _repl(match: re.Match[str]) -> str:
        ch = match.group(1)
        return " " if ch in ("n", "N") else ch

    return _VCARD_UNESCAPE_RE.sub(_repl, value)


def _split_unescaped_semicolons(value: str) -> list[str]:
    """Split a vCard structured property value on unescaped ';' delimiters."""
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(value)
    while i < n:
        ch = value[i]
        if ch == "\\" and i + 1 < n:
            buf.append(ch)
            buf.append(value[i + 1])
            i += 2
            continue
        if ch == ";":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


def _decode_vcard_qp_or_raw(raw_val: str, params_upper: list[str]) -> str:
    """Decode quoted-printable bytes if specified; otherwise return the raw value."""
    is_qp = any("QUOTED-PRINTABLE" in p for p in params_upper)
    charset = "utf-8"
    for p in params_upper:
        if p.startswith("CHARSET="):
            charset = p.split("=", 1)[1].strip().lower() or "utf-8"
    if is_qp:
        try:
            decoded_bytes = quopri.decodestring(raw_val.encode("ascii", errors="ignore"))
            return decoded_bytes.decode(charset, errors="replace")
        except (LookupError, ValueError):
            return raw_val
    return raw_val


def _decode_vcard_value(raw_val: str, params_upper: list[str]) -> str:
    decoded = _decode_vcard_qp_or_raw(raw_val, params_upper)
    if any("QUOTED-PRINTABLE" in p for p in params_upper):
        return decoded.strip()
    return _unescape_vcard_text(decoded).strip()


def _clean_vcard_tel(raw_tel: str) -> str:
    """Strip RFC 3966 tel: URI prefix and ;ext=/;phone-context= parameters."""
    val = raw_tel.strip()
    if val.lower().startswith("tel:"):
        val = val[4:].strip()
    if ";" in val:
        val = val.split(";", 1)[0].strip()
    return val


def _unfold_vcard_lines(text: str) -> list[str]:
    """Unfold quoted-printable soft breaks before RFC 2425/6350 whitespace folding."""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    unfolded: list[str] = []
    in_qp = False
    for line in raw_lines:
        if not unfolded:
            unfolded.append(line)
            in_qp = "QUOTED-PRINTABLE" in line.upper() and line.endswith("=")
            continue
        if in_qp:
            unfolded[-1] = unfolded[-1][:-1] + line
            in_qp = line.endswith("=")
            continue
        if line.startswith((" ", "\t")):
            unfolded[-1] += line[1:]
            in_qp = "QUOTED-PRINTABLE" in unfolded[-1].upper() and unfolded[-1].endswith("=")
            continue
        unfolded.append(line)
        in_qp = "QUOTED-PRINTABLE" in line.upper() and line.endswith("=")
    return unfolded


def _name_from_n_field(n_value: str) -> str:
    """Build 'First Middle Last' from vCard N property (Last;First;Middle;Prefix;Suffix)."""
    parts = [_unescape_vcard_text(p).strip() for p in _split_unescaped_semicolons(n_value)]
    family = parts[0] if len(parts) > 0 else ""
    given = parts[1] if len(parts) > 1 else ""
    middle = parts[2] if len(parts) > 2 else ""
    ordered = [p for p in (given, middle, family) if p]
    return " ".join(ordered).strip()


def parse_vcf(raw_bytes: bytes) -> list[ParsedContactEntry]:
    """Parse vCard 2.1 / 3.0 / 4.0 bytes into normalized contact entries."""
    text = _decode_text_bytes(raw_bytes)
    lines = _unfold_vcard_lines(text)
    entries: list[ParsedContactEntry] = []

    in_card = False
    fn_name = ""
    n_name = ""
    phones: list[str] = []

    for line in lines:
        stripped = line.strip()
        upper = stripped.upper()
        if upper == "BEGIN:VCARD":
            in_card = True
            fn_name = ""
            n_name = ""
            phones = []
            continue
        if upper == "END:VCARD":
            if in_card:
                best_name = (fn_name or n_name).strip()
                if best_name:
                    for raw_tel in phones:
                        digits = normalize_phone_digits(raw_tel)
                        if len(digits) >= 5:
                            entries.append(
                                ParsedContactEntry(
                                    name=best_name,
                                    phone_raw=raw_tel.strip(),
                                    digits=digits,
                                )
                            )
            in_card = False
            continue
        if not in_card or ":" not in stripped:
            continue

        prop_part, val_part = stripped.split(":", 1)
        prop_segments = prop_part.split(";")
        prop_name = prop_segments[0].strip().upper()
        if "." in prop_name:
            prop_name = prop_name.split(".", 1)[1]
        params_upper = [s.strip().upper() for s in prop_segments[1:]]

        if prop_name == "FN":
            decoded = _decode_vcard_value(val_part, params_upper)
            if decoded:
                fn_name = decoded
        elif prop_name == "N":
            raw_decoded = _decode_vcard_qp_or_raw(val_part, params_upper)
            candidate = _name_from_n_field(raw_decoded)
            if candidate:
                n_name = candidate
        elif prop_name == "TEL":
            decoded = _clean_vcard_tel(_decode_vcard_value(val_part, params_upper))
            if decoded:
                phones.append(decoded)

    return entries


def _is_phone_header(norm_col: str) -> bool:
    if "type" in norm_col or "label" in norm_col:
        return False
    return (
        "phone" in norm_col
        or "mobile" in norm_col
        or norm_col == "tel"
        or (norm_col.startswith("phone ") and norm_col.endswith("value"))
    )


def _cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return (row[idx] or "").strip()


def _extract_csv_row_name(row: list[str], name_cols: dict[str, int]) -> str:
    for key in ("name", "display name", "full name", "file as"):
        val = _cell(row, name_cols.get(key))
        if val:
            return val

    first = _cell(row, name_cols.get("first name")) or _cell(row, name_cols.get("given name"))
    middle = _cell(row, name_cols.get("middle name")) or _cell(
        row, name_cols.get("additional name")
    )
    last = _cell(row, name_cols.get("last name")) or _cell(row, name_cols.get("family name"))
    return " ".join(p for p in (first, middle, last) if p).strip()


def _extract_csv_row_phones(row: list[str], phone_indices: list[int]) -> list[str]:
    phones: list[str] = []
    for idx in phone_indices:
        raw_val = _cell(row, idx)
        if not raw_val:
            continue
        for part in re.split(r"\s*:::\s*|[,;]", raw_val):
            part = part.strip()
            if part:
                phones.append(part)
    return phones


def parse_csv(raw_bytes: bytes) -> list[ParsedContactEntry]:
    """Parse Google Contacts or Microsoft Outlook/People CSV bytes into contact entries."""
    text = _decode_text_bytes(raw_bytes)
    prev_limit = csv.field_size_limit()
    if prev_limit < _CSV_FIELD_SIZE_LIMIT:
        csv.field_size_limit(_CSV_FIELD_SIZE_LIMIT)
    try:
        reader = csv.reader(io.StringIO(text))
        header_row = next(reader, None)
        if not header_row:
            return []

        name_cols: dict[str, int] = {}
        phone_indices: list[int] = []
        for idx, raw_col in enumerate(header_row):
            norm_col = (raw_col or "").strip().lower()
            if not norm_col:
                continue
            name_cols.setdefault(norm_col, idx)
            if _is_phone_header(norm_col):
                phone_indices.append(idx)

        entries: list[ParsedContactEntry] = []
        for row in reader:
            name = _extract_csv_row_name(row, name_cols)
            if not name:
                continue
            for raw_tel in _extract_csv_row_phones(row, phone_indices):
                digits = normalize_phone_digits(raw_tel)
                if len(digits) >= 5:
                    entries.append(
                        ParsedContactEntry(
                            name=name,
                            phone_raw=raw_tel,
                            digits=digits,
                        )
                    )
    except csv.Error as exc:
        raise ValueError(f"Invalid CSV file: {exc}") from exc
    finally:
        if prev_limit < _CSV_FIELD_SIZE_LIMIT:
            csv.field_size_limit(prev_limit)

    return entries


def parse_contact_file(filename: str, raw_bytes: bytes) -> list[ParsedContactEntry]:
    """Dispatch contact book parsing based on file extension (.vcf or .csv)."""
    lower = (filename or "").strip().lower()
    if lower.endswith(".vcf"):
        return parse_vcf(raw_bytes)
    if lower.endswith(".csv"):
        return parse_csv(raw_bytes)
    raise ValueError("Unsupported contact file format. Please upload a .vcf or .csv file.")


def _has_conflicting_country_prefix(a_digits: str, b_digits: str, suffix_len: int) -> bool:
    """Return True when two numbers share a suffix but carry incompatible prefixes."""
    a_prefix = a_digits[:-suffix_len]
    b_prefix = b_digits[:-suffix_len]
    if a_prefix.startswith("00"):
        a_prefix = a_prefix[2:]
    if b_prefix.startswith("00"):
        b_prefix = b_prefix[2:]
    if not a_prefix or not b_prefix or a_prefix == "0" or b_prefix == "0":
        return False
    return a_prefix != b_prefix


def match_imported_contacts(
    entries: list[ParsedContactEntry],
    archive_contacts: list[dict],
) -> dict:
    """Match parsed entries against archive 1:1 contacts using exact and suffix matching."""
    by_exact: dict[str, dict] = {}
    by_suffix: dict[str, list[dict]] = {}

    for c in archive_contacts:
        num = str(c["number"])
        digits = normalize_phone_digits(num)
        if not digits:
            continue
        by_exact[digits] = c
        if digits.startswith("00"):
            by_exact.setdefault(digits[2:], c)
        if len(digits) >= 8:
            for length in range(8, len(digits) + 1):
                by_suffix.setdefault(digits[-length:], []).append(c)

    def _find_target(entry_digits: str) -> dict | None:
        if entry_digits in by_exact:
            return by_exact[entry_digits]
        if entry_digits.startswith("00") and entry_digits[2:] in by_exact:
            return by_exact[entry_digits[2:]]
        if entry_digits.startswith("0") and len(entry_digits) > 8 and entry_digits[1:] in by_exact:
            return by_exact[entry_digits[1:]]
        for length in range(min(len(entry_digits), 12), 7, -1):
            suf = entry_digits[-length:]
            candidates = by_suffix.get(suf)
            if candidates and len(candidates) == 1:
                cand_digits = normalize_phone_digits(str(candidates[0]["number"]))
                if _has_conflicting_country_prefix(entry_digits, cand_digits, length):
                    continue
                return candidates[0]
        return None

    matched_by_number: dict[str, list[str]] = {}
    target_by_number: dict[str, dict] = {}
    unmatched_count = 0

    for entry in entries:
        target = _find_target(entry.digits)
        if target is None:
            unmatched_count += 1
            continue
        num = str(target["number"])
        target_by_number[num] = target
        names = matched_by_number.setdefault(num, [])
        if entry.name not in names:
            names.append(entry.name)

    unsaved_matches: list[dict] = []
    saved_matches: list[dict] = []
    conflicts: list[dict] = []

    for num, names in matched_by_number.items():
        target = target_by_number[num]
        current_name = str(target.get("display_name") or "").strip()
        if len(names) > 1:
            conflicts.append(
                {
                    "number": num,
                    "current_name": current_name,
                    "candidate_names": names,
                    "folder": target.get("folder"),
                }
            )
            continue
        proposed = names[0]
        if not current_name:
            unsaved_matches.append(
                {
                    "number": num,
                    "current_name": "",
                    "proposed_name": proposed,
                    "folder": target.get("folder"),
                }
            )
        elif current_name != proposed:
            saved_matches.append(
                {
                    "number": num,
                    "current_name": current_name,
                    "proposed_name": proposed,
                    "folder": target.get("folder"),
                    "is_user_locked": bool(target.get("is_user_locked")),
                }
            )

    return {
        "total_parsed": len(entries),
        "unsaved_matches": unsaved_matches,
        "saved_matches": saved_matches,
        "conflicts": conflicts,
        "unmatched_count": unmatched_count,
    }
