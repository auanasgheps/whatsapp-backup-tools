"""Pure-Python vCard (.vcf) and CSV (.csv) contact book parser and matcher."""

from __future__ import annotations

import csv
import io
import quopri
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class ParsedContactEntry:
    """Single normalized (name, phone_digits) pair extracted from an import file."""

    name: str
    phone_raw: str
    digits: str


def normalize_phone_digits(raw: str) -> str:
    """Return digits-only representation of a phone number."""
    return re.sub(r"\D", "", raw or "")


def _decode_vcard_value(raw_val: str, params_upper: list[str]) -> str:
    is_qp = any("QUOTED-PRINTABLE" in p for p in params_upper)
    charset = "utf-8"
    for p in params_upper:
        if p.startswith("CHARSET="):
            charset = p.split("=", 1)[1].strip().lower() or "utf-8"
    if is_qp:
        try:
            decoded_bytes = quopri.decodestring(raw_val.encode("ascii", errors="ignore"))
            return decoded_bytes.decode(charset, errors="replace").strip()
        except Exception:
            return raw_val.strip()
    return raw_val.replace("\\,", ",").replace("\\;", ";").replace("\\n", " ").strip()


def _unfold_vcard_lines(text: str) -> list[str]:
    """Unfold RFC 2425/6350 folded lines and handle quoted-printable soft breaks."""
    raw_lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    unfolded: list[str] = []
    for line in raw_lines:
        if not unfolded:
            unfolded.append(line)
            continue
        if line.startswith((" ", "\t")):
            unfolded[-1] += line[1:]
        elif unfolded[-1].endswith("=") and "QUOTED-PRINTABLE" in unfolded[-1].upper():
            unfolded[-1] = unfolded[-1][:-1] + line
        else:
            unfolded.append(line)
    return unfolded


def _name_from_n_field(n_value: str) -> str:
    """Build 'First Middle Last' from vCard N property (Last;First;Middle;Prefix;Suffix)."""
    parts = [p.strip() for p in n_value.split(";")]
    family = parts[0] if len(parts) > 0 else ""
    given = parts[1] if len(parts) > 1 else ""
    middle = parts[2] if len(parts) > 2 else ""
    ordered = [p for p in (given, middle, family) if p]
    return " ".join(ordered).strip()


def parse_vcf(raw_bytes: bytes) -> list[ParsedContactEntry]:
    """Parse vCard 2.1 / 3.0 / 4.0 bytes into normalized contact entries."""
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff")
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
            decoded = _decode_vcard_value(val_part, params_upper)
            candidate = _name_from_n_field(decoded)
            if candidate:
                n_name = candidate
        elif prop_name == "TEL":
            decoded = _decode_vcard_value(val_part, params_upper)
            if decoded:
                phones.append(decoded)

    return entries


def _extract_csv_name(row: dict[str, str], lower_map: dict[str, str]) -> str:
    for key in ("name", "display name", "full name", "file as"):
        if key in lower_map:
            val = (row.get(lower_map[key]) or "").strip()
            if val:
                return val

    first = ""
    middle = ""
    last = ""
    for key in ("first name", "given name"):
        if key in lower_map and not first:
            first = (row.get(lower_map[key]) or "").strip()
    for key in ("middle name", "additional name"):
        if key in lower_map and not middle:
            middle = (row.get(lower_map[key]) or "").strip()
    for key in ("last name", "family name"):
        if key in lower_map and not last:
            last = (row.get(lower_map[key]) or "").strip()
    return " ".join(p for p in (first, middle, last) if p).strip()


def _extract_csv_phones(row: dict[str, str], lower_map: dict[str, str]) -> list[str]:
    phones: list[str] = []
    for norm_col, orig_col in lower_map.items():
        if (
            "phone" in norm_col
            or "mobile" in norm_col
            or norm_col == "tel"
            or (norm_col.startswith("phone ") and norm_col.endswith("value"))
        ):
            if "type" in norm_col or "label" in norm_col:
                continue
            raw_val = (row.get(orig_col) or "").strip()
            if not raw_val:
                continue
            for part in re.split(r"\s*:::\s*|[,;]", raw_val):
                part = part.strip()
                if part:
                    phones.append(part)
    return phones


def parse_csv(raw_bytes: bytes) -> list[ParsedContactEntry]:
    """Parse Google Contacts or Microsoft Outlook/People CSV bytes into contact entries."""
    text = raw_bytes.decode("utf-8", errors="replace").lstrip("\ufeff")
    try:
        reader = csv.DictReader(io.StringIO(text))
        if not reader.fieldnames:
            return []

        lower_map = {col.strip().lower(): col for col in reader.fieldnames if col}
        entries: list[ParsedContactEntry] = []

        for row in reader:
            name = _extract_csv_name(row, lower_map)
            if not name:
                continue
            for raw_tel in _extract_csv_phones(row, lower_map):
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

    return entries


def parse_contact_file(filename: str, raw_bytes: bytes) -> list[ParsedContactEntry]:
    """Dispatch contact book parsing based on file extension (.vcf or .csv)."""
    lower = (filename or "").strip().lower()
    if lower.endswith(".vcf"):
        return parse_vcf(raw_bytes)
    if lower.endswith(".csv"):
        return parse_csv(raw_bytes)
    raise ValueError("Unsupported contact file format. Please upload a .vcf or .csv file.")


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
