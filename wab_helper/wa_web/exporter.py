"""Record normalization, manifest building, and portable ZIP bundle export."""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from .browsers import probe_profile_lock
from .cache_store import extract_cached_avatars
from .firefox import probe_firefox_lock
from .gecko_sc import read_gecko_model_storage_stores
from .leveldb import read_leveldb_snapshot
from .models import (
    BrowserLockedError,
    DiscoveredProfile,
    canonicalize_jid,
    clean_text,
    normalize_timestamp_ms,
)
from .v8_ssv import _extract_store_objects, _find_model_storage_stores


def _pick_contact_record_fields(obj: dict[str, Any]) -> dict[str, Any]:
    """Extract normalized contact fields from a single IndexedDB contact object."""
    about = clean_text(obj.get("textStatusString"))
    about_ts = normalize_timestamp_ms(obj.get("textStatusLastUpdateTime")) if about else None
    pushname = clean_text(obj.get("pushname"))
    pn_created_ts = normalize_timestamp_ms(obj.get("phoneNumberCreatedAt"))
    candidates = [ts for ts in (about_ts, pn_created_ts) if ts is not None]
    return {
        "pushname": pushname,
        "about": about,
        "about_ts": about_ts,
        "source_updated_at": max(candidates) if candidates else 0,
    }


def _merge_entry(
    entries: dict[tuple[str, str], dict[str, Any]],
    key: tuple[str, str],
    fields: dict[str, Any],
) -> None:
    """Merge normalized metadata for a canonicalized (entity_type, entity_id)."""
    entity_type, entity_id = key
    target: dict[str, Any] | None = entries.get(key)
    if target is None:
        target = {
            "entity_type": entity_type,
            "entity_id": entity_id,
            "pushname": None,
            "about": None,
            "about_ts": None,
            "is_business": 0,
            "verified_name": None,
            "business_level": None,
            "is_smb": 0,
            "is_api": 0,
            "avatar_url_path": None,
            "avatar_url_paths": [],
            "source_updated_at": 0,
        }
        entries[key] = target

    if fields.get("pushname") and not target["pushname"]:
        target["pushname"] = fields["pushname"]
    if fields.get("about"):
        raw_existing_ts = target["about_ts"]
        existing_ts = int(raw_existing_ts) if isinstance(raw_existing_ts, int) else 0
        raw_inc_ts = fields.get("about_ts")
        incoming_ts = int(raw_inc_ts) if isinstance(raw_inc_ts, int) else 0
        if not target["about"] or incoming_ts >= existing_ts:
            target["about"] = fields["about"]
            if isinstance(raw_inc_ts, int):
                target["about_ts"] = raw_inc_ts
    if fields.get("is_business"):
        target["is_business"] = 1
    if fields.get("verified_name") and not target["verified_name"]:
        target["verified_name"] = fields["verified_name"]
    if fields.get("business_level") and not target["business_level"]:
        target["business_level"] = fields["business_level"]
    if fields.get("is_smb"):
        target["is_smb"] = 1
    if fields.get("is_api"):
        target["is_api"] = 1
    if fields.get("avatar_url_path") and not target["avatar_url_path"]:
        target["avatar_url_path"] = fields["avatar_url_path"]
    cand_paths: list[str] = target["avatar_url_paths"]
    for cand_path in fields.get("avatar_url_paths") or ():
        if cand_path and cand_path not in cand_paths:
            cand_paths.append(cand_path)
    raw_updated = fields.get("source_updated_at")
    inc_updated = raw_updated if isinstance(raw_updated, int) else 0
    existing_updated = target["source_updated_at"]
    if not isinstance(existing_updated, int):
        existing_updated = 0
    if inc_updated > existing_updated:
        target["source_updated_at"] = inc_updated


def _extract_t61_candidates(obj: dict[str, Any]) -> list[str]:
    """Extract distinct /v/t61 CDN relative paths in preference order."""
    paths: list[str] = []
    for field in ("fullDirectPath", "previewDirectPath", "eurl", "previewEurl"):
        raw = obj.get(field)
        if not isinstance(raw, str):
            continue
        idx = raw.find("/v/t61.")
        if idx >= 0:
            path_part = raw[idx:]
            q_idx = path_part.find("?")
            if q_idx >= 0:
                path_part = path_part[:q_idx]
            cleaned = path_part.strip()
            if cleaned and cleaned not in paths:
                paths.append(cleaned)
    return paths


def _extract_t61_path(obj: dict[str, Any]) -> str | None:
    """Extract canonical /v/t61 CDN relative path from a profile-pic-thumb object."""
    candidates = _extract_t61_candidates(obj)
    return candidates[0] if candidates else None


def _has_useful_metadata(
    entry: dict[str, Any], linked_lids: set[str], linked_phones: set[str]
) -> bool:
    """Return True only when an entry has cherry-picked useful metadata to export."""
    if any(
        entry.get(k) for k in ("pushname", "about", "verified_name", "is_business", "avatar_file")
    ):
        return True
    if entry["entity_type"] == "lid" and entry["entity_id"] in linked_lids:
        return True
    if entry["entity_type"] == "contact" and entry["entity_id"] in linked_phones:
        return True
    return False


def _collect_entries_from_stores(
    store_objects: dict[str, list[dict[str, Any]]],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, str]]:
    """Collect normalized entity dicts and @lid -> phone_digits mappings from parsed store objects."""
    entries: dict[tuple[str, str], dict[str, Any]] = {}
    lid_to_phone: dict[str, str] = {}

    for obj in store_objects.get("contact", ()):
        primary = canonicalize_jid(obj.get("id"))
        if primary is None:
            continue
        fields = _pick_contact_record_fields(obj)
        phone_key = canonicalize_jid(obj.get("phoneNumber"))
        if primary[0] == "lid" and phone_key is not None and phone_key[0] == "contact":
            lid_to_phone[primary[1]] = phone_key[1]
            _merge_entry(entries, phone_key, fields)
        _merge_entry(entries, primary, fields)

    for obj in store_objects.get("verified-business-name", ()):
        primary = canonicalize_jid(obj.get("id"))
        if primary is None:
            continue
        verified_name = clean_text(obj.get("name"))
        is_smb = 1 if obj.get("isSmb") else 0
        is_api = 1 if obj.get("isApi") else 0
        level = clean_text(obj.get("level"))
        if not (verified_name or is_smb or is_api):
            continue
        _merge_entry(
            entries,
            primary,
            {
                "is_business": 1,
                "verified_name": verified_name,
                "business_level": level,
                "is_smb": is_smb,
                "is_api": is_api,
                "source_updated_at": 0,
            },
        )

    for obj in store_objects.get("profile-pic-thumb", ()):
        primary = canonicalize_jid(obj.get("id"))
        if primary is None:
            continue
        t61_candidates = _extract_t61_candidates(obj)
        t61 = t61_candidates[0] if t61_candidates else None
        thumb_ts = normalize_timestamp_ms(obj.get("timestamp"))
        if not t61 and thumb_ts is None:
            continue
        _merge_entry(
            entries,
            primary,
            {
                "avatar_url_path": t61,
                "avatar_url_paths": t61_candidates,
                "source_updated_at": thumb_ts or 0,
            },
        )

    # Propagate business and avatar URL metadata across known @lid <-> phone aliases.
    for lid, phone in lid_to_phone.items():
        lid_key = ("lid", lid)
        phone_key = ("contact", phone)
        lid_entry = entries.get(lid_key)
        phone_entry = entries.get(phone_key)
        if lid_entry is not None and phone_entry is not None:
            _merge_entry(entries, phone_key, lid_entry)
            _merge_entry(entries, lid_key, phone_entry)
        elif lid_entry is not None:
            _merge_entry(entries, phone_key, lid_entry)

    return entries, lid_to_phone


def _collect_normalized_entries(
    records: dict[bytes, bytes],
) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, str]]:
    """Collect normalized entity dicts and @lid -> phone_digits mappings from IndexedDB records."""
    model_db_id, stores = _find_model_storage_stores(records)
    store_objects: dict[str, list[dict[str, Any]]] = {}
    for store_name in ("contact", "verified-business-name", "profile-pic-thumb"):
        if store_name in stores:
            store_objects[store_name] = _extract_store_objects(
                records, model_db_id, stores[store_name]
            )
    return _collect_entries_from_stores(store_objects)


def _build_manifest_from_entries(
    entries: dict[tuple[str, str], dict[str, Any]],
    lid_to_phone: dict[str, str],
    source_meta: dict[str, str],
    cached_avatars: dict[str, tuple[bytes, str]],
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Build cherry-picked manifest and referenced SHA-256 deduplicated avatar blobs."""
    all_avatar_blobs: dict[str, bytes] = {}
    t61_to_filename: dict[str, str] = {}
    for t61_path, (img_bytes, ext) in cached_avatars.items():
        sha_prefix = hashlib.sha256(img_bytes).hexdigest()[:16]
        arc_name = f"avatars/{sha_prefix}.{ext}"
        all_avatar_blobs[arc_name] = img_bytes
        t61_to_filename[t61_path] = arc_name

    referenced_files: set[str] = set()
    for entry in entries.values():
        matched_file: str | None = None
        candidates = entry.get("avatar_url_paths") or []
        if not candidates and isinstance(entry.get("avatar_url_path"), str):
            candidates = [entry["avatar_url_path"]]
        for t61 in candidates:
            if isinstance(t61, str) and t61 in t61_to_filename:
                matched_file = t61_to_filename[t61]
                break
        entry["avatar_file"] = matched_file
        if matched_file is not None:
            referenced_files.add(matched_file)

    avatar_blobs = {
        arc_name: blob
        for arc_name, blob in all_avatar_blobs.items()
        if arc_name in referenced_files
    }

    linked_lids = set(lid_to_phone.keys())
    linked_phones = set(lid_to_phone.values())

    contacts_out: list[dict[str, Any]] = []
    groups_out: list[dict[str, Any]] = []
    for key in sorted(entries.keys()):
        entry = entries[key]
        if not _has_useful_metadata(entry, linked_lids, linked_phones):
            continue
        clean_entry = {
            "entity_type": entry["entity_type"],
            "entity_id": entry["entity_id"],
            "pushname": entry["pushname"],
            "about": entry["about"],
            "about_ts": entry["about_ts"],
            "is_business": entry["is_business"],
            "verified_name": entry["verified_name"],
            "business_level": entry["business_level"],
            "is_smb": entry["is_smb"],
            "is_api": entry["is_api"],
            "avatar_file": entry["avatar_file"],
            "source_updated_at": entry["source_updated_at"],
        }
        if entry["entity_type"] == "group":
            groups_out.append(clean_entry)
        else:
            contacts_out.append(clean_entry)

    lid_mappings = [
        {"lid": lid, "phone_digits": phone} for lid, phone in sorted(lid_to_phone.items())
    ]

    manifest = {
        "schema_version": 1,
        "exported_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source_meta": source_meta,
        "contacts": contacts_out,
        "groups": groups_out,
        "lid_mappings": lid_mappings,
    }
    return manifest, avatar_blobs


def build_manifest_and_avatars(
    records: dict[bytes, bytes],
    source_meta: dict[str, str],
    cached_avatars: dict[str, tuple[bytes, str]],
) -> tuple[dict[str, Any], dict[str, bytes]]:
    """Build cherry-picked manifest and SHA-256 deduplicated avatar file blobs."""
    entries, lid_to_phone = _collect_normalized_entries(records)
    return _build_manifest_from_entries(entries, lid_to_phone, source_meta, cached_avatars)


def build_manifest_from_records(
    records: dict[bytes, bytes],
    source_meta: dict[str, str],
) -> dict[str, Any]:
    """Parse IndexedDB records without external cache avatars and return manifest dict."""
    manifest, _ = build_manifest_and_avatars(records, source_meta, {})
    return manifest


def write_export_bundle(
    manifest: dict[str, Any], avatar_blobs: dict[str, bytes], output_path: Path
) -> Path:
    """Write normalized manifest and deduplicated avatars atomically into a zip archive."""
    resolved = output_path.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")

    fd, tmp_name = tempfile.mkstemp(
        prefix=".wa_web_export_", suffix=".zip", dir=str(resolved.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("manifest.json", payload)
            for arc_name in sorted(avatar_blobs.keys()):
                zf.writestr(arc_name, avatar_blobs[arc_name])
        os.replace(tmp_path, resolved)
    except BaseException:
        if tmp_path.exists():
            tmp_path.unlink()
        raise
    return resolved


def write_export_zip(manifest: dict[str, Any], output_path: Path) -> Path:
    """Write manifest-only zip archive cleanly."""
    return write_export_bundle(manifest, {}, output_path)


def export_profile_to_zip(
    profile: DiscoveredProfile, output_path: Path, os_name: str
) -> dict[str, Any]:
    """Verify profile lock, extract IndexedDB + cached avatars, and write portable zip."""
    if profile.engine == "gecko":
        locked, reason = probe_firefox_lock(profile.profile_dir, os_name)
    else:
        locked, reason = probe_profile_lock(profile.user_data_dir, profile.leveldb_dir, os_name)
    if locked:
        raise BrowserLockedError(
            f"{profile.browser_name} profile '{profile.profile_folder}' is currently locked "
            f"({reason}). Please close {profile.browser_name} completely and retry."
        )

    if profile.engine == "gecko":
        store_objects = read_gecko_model_storage_stores(profile.leveldb_dir)
        entries, lid_to_phone = _collect_entries_from_stores(store_objects)
    else:
        records = read_leveldb_snapshot(profile.leveldb_dir)
        entries, lid_to_phone = _collect_normalized_entries(records)
    wanted_t61: set[str] = set()
    for e in entries.values():
        for cand in e.get("avatar_url_paths") or ():
            if isinstance(cand, str):
                wanted_t61.add(cand)
        if isinstance(e.get("avatar_url_path"), str):
            wanted_t61.add(e["avatar_url_path"])
    cached_avatars = extract_cached_avatars(profile.cache_dirs, wanted_t61)
    manifest, avatar_blobs = _build_manifest_from_entries(
        entries,
        lid_to_phone,
        {
            "os": os_name,
            "browser": profile.browser_name,
            "profile": profile.profile_folder,
        },
        cached_avatars,
    )
    write_export_bundle(manifest, avatar_blobs, output_path)
    return manifest
