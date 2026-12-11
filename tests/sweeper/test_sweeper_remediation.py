"""Regression tests for Wave 1 remediation fixes in wab_sweeper."""

from __future__ import annotations

import csv
import hashlib
import logging
import runpy
import shutil
import sqlite3
import sys
from pathlib import Path

import pytest
from shared import adb
from tests.sweeper.conftest import (
    FakeAndroidDevice,
    create_synthetic_archive,
    install_fake_device,
)
from wab_sweeper.config import load_config
from wab_sweeper.executor import (
    _apply_permissions_and_timestamps,
    _push_items_to_device,
    execute_restore,
    execute_sweep,
    execute_undo_last,
)
from wab_sweeper.main import run_cli
from wab_sweeper.planner import list_archive_chats, plan_restore, plan_sweep
from wab_sweeper.sweeper_db import create_sweep_batch, open_sweeper_db


def _make_logger() -> logging.Logger:
    logger = logging.getLogger("test_sweeper_remediation")
    logger.handlers.clear()
    logger.addHandler(logging.NullHandler())
    return logger


def _move_dbs_to_whatsapp_databases(archive_dir: Path) -> None:
    wa_db_dir = archive_dir / "Whatsapp Databases"
    wa_db_dir.mkdir(parents=True, exist_ok=True)
    for name in ("msgstore.db", "preserved_messages.db"):
        src = archive_dir / name
        if src.is_file():
            shutil.move(str(src), str(wa_db_dir / name))


def _write_cfg(
    cfg_path: Path,
    archive_dir: Path,
    *,
    dry_run: bool = True,
    android_user_id: int = 0,
    business: bool | None = None,
    older_than: str = "1y",
    chat_id: str | None = "15550101@s.whatsapp.net",
    chat_name: str | None = "Alice",
) -> Path:
    lines = [
        "[general]",
        f'archive = "{archive_dir.as_posix()}"',
        f"dry_run = {'true' if dry_run else 'false'}",
        f"android_user_id = {android_user_id}",
    ]
    if business is not None:
        lines.append(f"business = {'true' if business else 'false'}")
    lines.extend(["", "[sweep]", f'older_than = "{older_than}"'])
    if chat_id and chat_name:
        lines.extend(
            [
                "",
                "[sweep.chat]",
                f'id = "{chat_id}"',
                f'name = "{chat_name}"',
            ]
        )
    cfg_path.write_text("\n".join(lines), encoding="utf-8")
    return cfg_path


class TestWhatsappDatabasesLayout:
    def test_resolves_msgstore_and_preserved_inside_whatsapp_databases(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        img_raw = b"IMG-NORMAL-001"
        pres_raw = b"IMG-PRESERVED-002"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice (0015550101)", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[
                (1, 1, 0, "k1", 0, 1600000000000, 1, 0),
                (2, 1, 0, "k2", 0, 1600000000000, 1, 0),
            ],
            media_rows=[
                (1, 1, "Media/WhatsApp Images/IMG-001.jpg", "image/jpeg"),
                (2, 1, "Media/WhatsApp Images/IMG-PRES.jpg", "image/jpeg"),
            ],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-001.jpg",
                    "archive_path": "Contacts/Alice (0015550101)/IMG-001.jpg",
                    "raw_bytes": img_raw,
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-PRES.jpg",
                    "archive_path": "Contacts/Alice (0015550101)/IMG-PRES.jpg",
                    "raw_bytes": pres_raw,
                },
            ],
            preserved_rows=[
                (
                    "15550101@s.whatsapp.net",
                    "k2",
                    "Media/WhatsApp Images/IMG-PRES.jpg",
                    "Contacts/Alice (0015550101)/IMG-PRES.jpg",
                )
            ],
        )
        _move_dbs_to_whatsapp_databases(archive_dir)

        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-001.jpg", img_raw)
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-PRES.jpg", pres_raw)

        chats = list_archive_chats(str(archive_dir), None)
        assert len(chats) == 1 and chats[0].display_name == "Alice"

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        plan = plan_sweep(cfg, _make_logger())
        assert [c.remote_path.rsplit("/", 1)[-1] for c in plan.candidates] == ["IMG-001.jpg"]
        assert {s.remote_path.rsplit("/", 1)[-1]: s.reason for s in plan.skipped} == {
            "IMG-PRES.jpg": "preserved_message_protected"
        }

        # Remove IMG-001 from phone and verify plan_restore also finds DBs under Whatsapp Databases/
        dev._to_host(f"{media_root}/WhatsApp Images/IMG-001.jpg").unlink()
        _, _, _, restore_items = plan_restore(cfg, _make_logger())
        assert [i["remote_path"].rsplit("/", 1)[-1] for i in restore_items] == ["IMG-001.jpg"]


class TestExifStampedRestoreAndUndo:
    def test_exif_stamped_restore_collision_and_undo_use_disk_md5(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"ORIGINAL-UNSTAMPED-BYTES"
        disk_bytes = b"EXIF-STAMPED-ARCHIVE-BYTES-LONGER"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice (0015550101)", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/IMG-EXIF.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-EXIF.jpg",
                    "archive_path": "Contacts/Alice (0015550101)/IMG-EXIF.jpg",
                    "raw_bytes": raw_bytes,
                    "disk_bytes": disk_bytes,
                    "exif_stamped": 1,
                }
            ],
        )

        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        logger = _make_logger()
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        remote_rp = f"{media_root}/WhatsApp Images/IMG-EXIF.jpg"

        # 1. Restore missing EXIF-stamped file -> post-push MD5 matches disk_bytes
        serial, mroot, pkg, items = plan_restore(cfg, logger)
        assert len(items) == 1
        assert items[0]["expected_md5"] == hashlib.md5(disk_bytes).digest()
        res = execute_restore(cfg, serial, mroot, pkg, items, logger)
        assert res["restored_count"] == 1
        assert dev.read_bytes(remote_rp) == disk_bytes

        # 2. Collision check when phone already has the EXIF-stamped bytes -> skip cleanly
        pushed_before = list(dev._pushed_files)
        verified, conflicts = _push_items_to_device(
            serial, mroot, str(archive_dir), items, logger, None, None, None
        )
        assert verified == [remote_rp]
        assert conflicts == []
        assert dev._pushed_files == pushed_before

        # 3. Sweep unstamped file on phone, then undo restores EXIF-stamped disk copy cleanly
        dev.put_file(remote_rp, raw_bytes)
        plan = plan_sweep(cfg, logger)
        assert len(plan.candidates) == 1
        sweep_res = execute_sweep(cfg, plan, logger)
        assert sweep_res["deleted_count"] == 1
        assert not dev.exists(remote_rp)

        undo_res = execute_undo_last(str(archive_dir), None, 0, logger, False)
        assert undo_res["restored_count"] == 1
        assert dev.read_bytes(remote_rp) == disk_bytes


class TestCliExecuteAndPrecedence:
    def test_dry_run_false_in_config_requires_execute_flag(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"PAYLOAD-001"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice (0015550101)", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/IMG-001.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-001.jpg",
                    "archive_path": "Contacts/Alice (0015550101)/IMG-001.jpg",
                    "raw_bytes": raw_bytes,
                }
            ],
        )
        cfg_path = _write_cfg(tmp_path / "cfg.toml", archive_dir, dry_run=False)
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        rp = f"{media_root}/WhatsApp Images/IMG-001.jpg"
        dev.put_file(rp, raw_bytes)

        # Even with dry_run = false in config.toml, sweep without --execute does not delete
        assert run_cli(["sweep", "--config", str(cfg_path)]) == 0
        assert dev.exists(rp)

        # Remove from phone -> restore without --execute does not push
        dev._to_host(rp).unlink()
        assert run_cli(["restore", "--config", str(cfg_path)]) == 0
        assert not dev.exists(rp)

        # Seed a deleted sweep -> undo without --execute does not push
        sconn = open_sweeper_db(str(archive_dir))
        create_sweep_batch(
            sconn,
            "sweep_test_dry",
            dev.serial,
            [
                {
                    "remote_path": rp,
                    "archive_path": "Contacts/Alice (0015550101)/IMG-001.jpg",
                    "chat_jid": "15550101@s.whatsapp.net",
                    "size_bytes": len(raw_bytes),
                }
            ],
            "2026-01-01T00:00:00+00:00",
        )
        sconn.execute(
            "UPDATE adb_sweep_state SET status = 'deleted', completed_at = '2026-01-01T00:00:01+00:00'"
        )
        sconn.commit()
        sconn.close()

        assert run_cli(["undo", "--last", "--config", str(cfg_path)]) == 0
        assert not dev.exists(rp)

        # undo --execute aborts unless CONFIRM or --yes
        monkeypatch.setattr("builtins.input", lambda _: "no")
        assert run_cli(["undo", "--last", "--config", str(cfg_path), "--execute"]) == 1
        assert not dev.exists(rp)

        monkeypatch.setattr("builtins.input", lambda _: "CONFIRM")
        assert run_cli(["undo", "--last", "--config", str(cfg_path), "--execute"]) == 0
        assert dev.exists(rp)

    def test_undo_android_user_id_cli_overrides_config(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"USER999-BYTES"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice (0015550101)", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/IMG-001.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-001.jpg",
                    "archive_path": "Contacts/Alice (0015550101)/IMG-001.jpg",
                    "raw_bytes": raw_bytes,
                }
            ],
        )
        # Config specifies android_user_id = 999, but CLI explicitly passes --android-user-id 0
        cfg_path = _write_cfg(tmp_path / "cfg.toml", archive_dir, android_user_id=999)
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)

        seen_media_roots: list[str] = []
        orig_enum = dev.enumerate_files

        def _capture_enum(root: str):
            seen_media_roots.append(root)
            return orig_enum(root)

        monkeypatch.setattr(
            adb, "enumerate_remote_files_for_device", lambda root, ser, log: _capture_enum(root)
        )

        sconn = open_sweeper_db(str(archive_dir))
        rp = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images/IMG-001.jpg"
        create_sweep_batch(
            sconn,
            "sweep_uid",
            dev.serial,
            [
                {
                    "remote_path": rp,
                    "archive_path": "Contacts/Alice (0015550101)/IMG-001.jpg",
                    "chat_jid": "15550101@s.whatsapp.net",
                    "size_bytes": len(raw_bytes),
                }
            ],
            "2026-01-01T00:00:00+00:00",
        )
        sconn.execute("UPDATE adb_sweep_state SET status = 'deleted'")
        sconn.commit()
        sconn.close()

        rc = run_cli(
            [
                "undo",
                "--last",
                "--config",
                str(cfg_path),
                "--android-user-id",
                "0",
                "--execute",
                "--yes",
            ]
        )
        assert rc == 0
        assert seen_media_roots == ["/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"]

    def test_module_main_propagates_nonzero_exit_code(self, tmp_path: Path, monkeypatch):
        monkeypatch.setattr(
            sys, "argv", ["wab-sweeper", "sweep", "--config", str(tmp_path / "missing.toml")]
        )
        with pytest.raises(SystemExit) as exc_info:
            runpy.run_module("wab_sweeper", run_name="__main__")
        assert exc_info.value.code == 1


class TestExecutorIsolationReportsAndHardening:
    def test_incomplete_sweep_isolated_across_different_configs_and_safe_targets(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        create_synthetic_archive(
            archive_dir,
            contacts=[
                ("15550101", "Alice (0015550101)", "Alice"),
                ("15550102", "Bob (0015550102)", "Bob"),
            ],
            groups=[],
            jids=[
                (1, "15550101", "s.whatsapp.net"),
                (2, "15550102", "s.whatsapp.net"),
            ],
            chats=[(1, 1, None), (2, 2, None)],
            messages=[
                (1, 1, 0, "k1", 0, 1600000000000, 1, 0),
                (2, 2, 0, "k2", 0, 1600000000000, 1, 0),
            ],
            media_rows=[
                (1, 1, "Media/WhatsApp Images/IMG-ALICE.jpg", "image/jpeg"),
                (2, 2, "Media/WhatsApp Images/IMG-BOB.jpg", "image/jpeg"),
            ],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-ALICE.jpg",
                    "archive_path": "Contacts/Alice (0015550101)/IMG-ALICE.jpg",
                    "raw_bytes": b"ALICE-BYTES",
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-BOB.jpg",
                    "archive_path": "Contacts/Bob (0015550102)/IMG-BOB.jpg",
                    "raw_bytes": b"BOB-BYTES",
                },
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        rp_alice = f"{media_root}/WhatsApp Images/IMG-ALICE.jpg"
        rp_bob = f"{media_root}/WhatsApp Images/IMG-BOB.jpg"
        dev.put_file(rp_alice, b"ALICE-BYTES")
        dev.put_file(rp_bob, b"BOB-BYTES")

        # Simulate interrupted sweep for Alice
        sconn = open_sweeper_db(str(archive_dir))
        create_sweep_batch(
            sconn,
            "sweep_alice_old",
            dev.serial,
            [
                {
                    "remote_path": rp_alice,
                    "archive_path": "Contacts/Alice (0015550101)/IMG-ALICE.jpg",
                    "chat_jid": "15550101@s.whatsapp.net",
                    "size_bytes": 11,
                }
            ],
            "2026-01-01T00:00:00+00:00",
            config_hash="old_alice_hash",
        )
        sconn.close()

        # Run sweep for Bob -> must close out sweep_alice_old as 'failed' and create a NEW sweep_id
        cfg_bob = load_config(
            str(
                _write_cfg(
                    tmp_path / "bob.toml",
                    archive_dir,
                    chat_id="15550102@s.whatsapp.net",
                    chat_name="Bob",
                )
            )
        )
        logger = _make_logger()
        plan_bob = plan_sweep(cfg_bob, logger)
        res_bob = execute_sweep(cfg_bob, plan_bob, logger)
        assert res_bob["sweep_id"] != "sweep_alice_old"
        assert res_bob["deleted_count"] == 1
        assert dev.exists(rp_alice)
        assert not dev.exists(rp_bob)

        conn = sqlite3.connect(archive_dir / ".wab-sweeper.db")
        rows = conn.execute("SELECT sweep_id, remote_path, status FROM adb_sweep_state").fetchall()
        conn.close()
        by_id = {(r[0], r[1]): r[2] for r in rows}
        assert by_id[("sweep_alice_old", rp_alice)] == "failed"
        assert by_id[(res_bob["sweep_id"], rp_bob)] == "deleted"

    def test_safe_targets_excluded_rows_marked_failed(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice (0015550101)", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/IMG-001.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-001.jpg",
                    "archive_path": "Contacts/Alice (0015550101)/IMG-001.jpg",
                    "raw_bytes": b"BYTES",
                }
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        logger = _make_logger()
        plan = plan_sweep(cfg, logger)

        # Inject a candidate outside media_root that gets rejected by safe_targets
        from dataclasses import replace

        from wab_sweeper.planner import SweepCandidate

        bad_candidate = SweepCandidate(
            remote_path="/storage/emulated/0/Outside/evil.jpg",
            original_path="Media/WhatsApp Images/evil.jpg",
            archive_path="Contacts/Alice/evil.jpg",
            abs_archive_path=str(archive_dir / "evil.jpg"),
            size_bytes=5,
            file_hash_hex="00" * 16,
            chat_jid="15550101@s.whatsapp.net",
            message_timestamp_ms=1600000000000,
            media_type="image",
            shared_chats=["15550101@s.whatsapp.net"],
        )
        bad_plan = replace(plan, candidates=[bad_candidate])
        res = execute_sweep(cfg, bad_plan, logger)
        assert res["deleted_count"] == 0
        assert res["failed_count"] == 1

        conn = sqlite3.connect(archive_dir / ".wab-sweeper.db")
        statuses = [r[0] for r in conn.execute("SELECT status FROM adb_sweep_state").fetchall()]
        conn.close()
        assert statuses == ["failed"]

    def test_mid_batch_push_failure_preserves_conflicts_and_permissions(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        arc1 = archive_dir / "Contacts" / "Alice" / "IMG-1.jpg"
        arc1.parent.mkdir(parents=True, exist_ok=True)
        arc1.write_bytes(b"ARCHIVE-IMG-1")
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)

        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        rp1 = f"{media_root}/WhatsApp Images/IMG-1.jpg"
        rp2 = f"{media_root}/WhatsApp Images/IMG-2.jpg"
        dev.put_file(rp1, b"CONFLICTING-REMOTE-1")

        items = [
            {
                "remote_path": rp1,
                "archive_path": "Contacts/Alice/IMG-1.jpg",
                "abs_archive_path": str(arc1),
                "size_bytes": len(b"ARCHIVE-IMG-1"),
                "expected_md5": hashlib.md5(b"ARCHIVE-IMG-1").digest(),
                "timestamp_ms": 1600000000000,
            },
            {
                "remote_path": rp2,
                "archive_path": "Contacts/Alice/IMG-2.jpg",
                "abs_archive_path": str(archive_dir / "Contacts" / "Alice" / "MISSING.jpg"),
                "size_bytes": 10,
                "expected_md5": b"\x00" * 16,
                "timestamp_ms": 1600000000000,
            },
        ]

        with pytest.raises(FileNotFoundError, match="Local archive file missing"):
            _push_items_to_device(
                dev.serial, media_root, str(archive_dir), items, _make_logger(), None, None, None
            )

        # Item 1's conflict CSV and chmod/touch must still be preserved despite item 2 failing
        conflict_csvs = list(archive_dir.glob("restore_conflicts_*.csv"))
        assert len(conflict_csvs) == 1
        rows = list(csv.DictReader(conflict_csvs[0].open(encoding="utf-8")))
        assert len(rows) == 1 and rows[0]["remote_path"] == rp1
        assert dev._chmod_calls == [("664", rp1)]
        assert len(dev._touch_calls) == 1 and dev._touch_calls[0][1] == rp1

    def test_mid_batch_sweep_failure_writes_partial_report(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        messages = []
        media_rows = []
        archive_files = []
        blobs = {}
        for idx in range(1, 261):
            fname = f"IMG-{idx:03d}.jpg"
            orig = f"Media/WhatsApp Images/{fname}"
            payload = f"DATA-{idx}".encode()
            blobs[f"{media_root}/WhatsApp Images/{fname}"] = payload
            messages.append((idx, 1, 0, f"k{idx}", 0, 1600000000000, 1, 0))
            media_rows.append((idx, 1, orig, "image/jpeg"))
            archive_files.append(
                {
                    "original_path": orig,
                    "archive_path": f"Contacts/Alice/{fname}",
                    "raw_bytes": payload,
                }
            )
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=messages,
            media_rows=media_rows,
            archive_files=archive_files,
        )
        dev = FakeAndroidDevice(tmp_path / "phone", disconnect_after_scripts=1)
        install_fake_device(monkeypatch, dev)
        for rp, data in blobs.items():
            dev.put_file(rp, data)

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        logger = _make_logger()
        plan = plan_sweep(cfg, logger)
        with pytest.raises(RuntimeError, match="Simulated USB disconnect"):
            execute_sweep(cfg, plan, logger)

        reports = list(archive_dir.glob("swept_media_report_*.csv"))
        assert len(reports) == 1
        rows = list(csv.DictReader(reports[0].open(encoding="utf-8")))
        assert len(rows) == 250

    def test_quota_probe_walks_up_when_media_root_missing_and_chmod_is_best_effort(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        arc1 = archive_dir / "Contacts" / "Alice" / "IMG-1.jpg"
        arc1.parent.mkdir(parents=True, exist_ok=True)
        arc1.write_bytes(b"IMG-1")
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)

        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        probed: list[str] = []

        def _fake_free_kb(serial, rp, logger):
            probed.append(rp)
            if rp != "/storage/emulated/0":
                raise RuntimeError(f"Unexpected 'df -k' output for '{rp}': ''")
            return 20 * 1024 * 1024

        monkeypatch.setattr(adb, "get_remote_free_kb", _fake_free_kb)

        items = [
            {
                "remote_path": f"{media_root}/WhatsApp Images/IMG-1.jpg",
                "archive_path": "Contacts/Alice/IMG-1.jpg",
                "abs_archive_path": str(arc1),
                "size_bytes": 5,
                "expected_md5": hashlib.md5(b"IMG-1").digest(),
                "timestamp_ms": 1600000000000,
            }
        ]
        restored, _ = _push_items_to_device(
            dev.serial, media_root, str(archive_dir), items, _make_logger(), None, None, None
        )
        assert len(restored) == 1
        assert "/storage/emulated/0" in probed

        # chmod failure in _apply_permissions_and_timestamps must not raise
        monkeypatch.setattr(
            adb,
            "run_adb_shell_script",
            lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("chmod unsupported")),
        )
        _apply_permissions_and_timestamps(dev.serial, items, _make_logger())


class TestConfigValidationDbMigrationAndIntegrity:
    def test_config_rejects_non_string_log_device_and_non_bool_business(self, tmp_path: Path):
        for body, err in [
            ('[general]\narchive = "/tmp/a"\nlog = 123\n', "log must be a string"),
            ('[general]\narchive = "/tmp/a"\ndevice = false\n', "device must be a string"),
            ('[general]\narchive = "/tmp/a"\nbusiness = "yes"\n', "business must be a boolean"),
        ]:
            p = tmp_path / "bad.toml"
            p.write_text(body, encoding="utf-8")
            with pytest.raises(ValueError, match=err):
                load_config(str(p))

    def test_sweeper_db_v1_migrates_to_v2_with_config_hash(self, tmp_path: Path):
        db_path = tmp_path / ".wab-sweeper.db"
        conn = sqlite3.connect(db_path)
        conn.executescript(
            """
            CREATE TABLE adb_sweep_state (
                sweep_id TEXT NOT NULL,
                device_serial TEXT NOT NULL,
                remote_path TEXT NOT NULL,
                archive_path TEXT NOT NULL,
                chat_jid TEXT,
                size_bytes INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at TEXT NOT NULL,
                completed_at TEXT,
                undone_at TEXT,
                PRIMARY KEY (sweep_id, remote_path, device_serial)
            );
            PRAGMA user_version = 1;
            """
        )
        conn.close()

        migrated = open_sweeper_db(str(tmp_path))
        try:
            cols = {r["name"] for r in migrated.execute("PRAGMA table_info(adb_sweep_state)")}
            assert "config_hash" in cols
            assert migrated.execute("PRAGMA user_version").fetchone()[0] == 2
        finally:
            migrated.close()

    def test_business_override_and_local_bitrot_protection(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"ORIGINAL-BYTES-123"
        corrupted_disk = b"CORRUPTED-BYTE-123"  # exact same length!
        assert len(raw_bytes) == len(corrupted_disk)

        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/IMG-001.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-001.jpg",
                    "archive_path": "Contacts/Alice/IMG-001.jpg",
                    "raw_bytes": raw_bytes,
                    "disk_bytes": corrupted_disk,
                    "exif_stamped": 0,
                }
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        biz_root = "/storage/emulated/0/Android/media/com.whatsapp.w4b/WhatsApp Business/Media"
        dev.put_file(f"{biz_root}/WhatsApp Images/IMG-001.jpg", raw_bytes)

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir, business=True)))
        logger = _make_logger()
        plan = plan_sweep(cfg, logger)
        assert plan.package_name == "com.whatsapp.w4b"
        assert plan.media_root == biz_root
        assert plan.candidates == []
        assert [s.reason for s in plan.skipped] == ["hash_mismatch"]

        # plan_restore must also skip locally corrupted copy
        dev._to_host(f"{biz_root}/WhatsApp Images/IMG-001.jpg").unlink()
        _, _, _, restore_items = plan_restore(cfg, logger)
        assert restore_items == []
