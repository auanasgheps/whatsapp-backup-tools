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


class TestPlannerAndMainAuditFixes:
    def test_unknown_timestamp_skipped_when_cutoff_configured(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"UNREFERENCED-NO-TS-001"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-NO-TS.jpg",
                    "archive_path": "Contacts/Alice/IMG-NO-TS.jpg",
                    "raw_bytes": raw_bytes,
                    "timestamp_ms": None,
                }
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-NO-TS.jpg", raw_bytes)

        cfg = load_config(
            str(
                _write_cfg(
                    tmp_path / "cfg.toml",
                    archive_dir,
                    older_than="1y",
                    chat_id=None,
                    chat_name=None,
                )
            )
        )
        plan = plan_sweep(cfg, _make_logger())
        assert plan.candidates == []
        assert [s.reason for s in plan.skipped] == ["unknown_timestamp"]

    def test_preserved_check_scans_all_copies_not_only_first(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"SHARED-PRESERVED-COPY-001"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/IMG-MULTI.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-MULTI.jpg",
                    "archive_path": "Contacts/Alice/copy1.jpg",
                    "raw_bytes": raw_bytes,
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-MULTI.jpg",
                    "archive_path": "Contacts/Alice/copy2_preserved.jpg",
                    "raw_bytes": raw_bytes,
                },
            ],
            preserved_rows=[
                (
                    "15550101@s.whatsapp.net",
                    "k1",
                    "",
                    "Contacts/Alice/copy2_preserved.jpg",
                )
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-MULTI.jpg", raw_bytes)

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        plan = plan_sweep(cfg, _make_logger())
        assert plan.candidates == []
        assert [s.reason for s in plan.skipped] == ["preserved_message_protected"]

    def test_exif_stamped_truncation_guard_rejects_truncated_copy(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        remote_bytes = b"X" * 1000
        truncated_local = b"X" * 500  # 50% < 90% threshold
        intact_local = b"X" * 1020  # >= 90% threshold
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[
                (1, 1, 0, "k1", 0, 1600000000000, 1, 0),
                (2, 1, 0, "k2", 0, 1600000000000, 1, 0),
            ],
            media_rows=[
                (1, 1, "Media/WhatsApp Images/IMG-TRUNC.jpg", "image/jpeg"),
                (2, 1, "Media/WhatsApp Images/IMG-OK.jpg", "image/jpeg"),
            ],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-TRUNC.jpg",
                    "archive_path": "Contacts/Alice/IMG-TRUNC.jpg",
                    "raw_bytes": remote_bytes,
                    "disk_bytes": truncated_local,
                    "exif_stamped": 1,
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-OK.jpg",
                    "archive_path": "Contacts/Alice/IMG-OK.jpg",
                    "raw_bytes": remote_bytes,
                    "disk_bytes": intact_local,
                    "exif_stamped": 1,
                },
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-TRUNC.jpg", remote_bytes)
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-OK.jpg", remote_bytes)

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        plan = plan_sweep(cfg, _make_logger())
        assert [c.original_path for c in plan.candidates] == ["Media/WhatsApp Images/IMG-OK.jpg"]
        assert len(plan.skipped) == 1
        assert plan.skipped[0].reason == "hash_mismatch"
        assert "truncated" in plan.skipped[0].details.lower()

    def test_plan_restore_retries_size_mismatch_and_incomplete_restore_state(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        b_ok = b"INTACT-REMOTE-FILE-001"
        b_mismatch = b"MISMATCH-REMOTE-FILE-002"
        b_pushed = b"PUSHED-STATE-FILE-003"
        b_failed = b"FAILED-STATE-FILE-004"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[
                (1, 1, 0, "k1", 0, 1600000000000, 1, 0),
                (2, 1, 0, "k2", 0, 1600000000000, 1, 0),
                (3, 1, 0, "k3", 0, 1600000000000, 1, 0),
                (4, 1, 0, "k4", 0, 1600000000000, 1, 0),
            ],
            media_rows=[
                (1, 1, "Media/WhatsApp Images/IMG-OK.jpg", "image/jpeg"),
                (2, 1, "Media/WhatsApp Images/IMG-MISMATCH.jpg", "image/jpeg"),
                (3, 1, "Media/WhatsApp Images/IMG-PUSHED.jpg", "image/jpeg"),
                (4, 1, "Media/WhatsApp Images/IMG-FAILED.jpg", "image/jpeg"),
            ],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-OK.jpg",
                    "archive_path": "Contacts/Alice/IMG-OK.jpg",
                    "raw_bytes": b_ok,
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-MISMATCH.jpg",
                    "archive_path": "Contacts/Alice/IMG-MISMATCH.jpg",
                    "raw_bytes": b_mismatch,
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-PUSHED.jpg",
                    "archive_path": "Contacts/Alice/IMG-PUSHED.jpg",
                    "raw_bytes": b_pushed,
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-FAILED.jpg",
                    "archive_path": "Contacts/Alice/IMG-FAILED.jpg",
                    "raw_bytes": b_failed,
                },
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-OK.jpg", b_ok)
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-MISMATCH.jpg", b_mismatch[:5])
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-PUSHED.jpg", b_pushed)
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-FAILED.jpg", b_failed)

        conn = open_sweeper_db(str(archive_dir))
        try:
            conn.executemany(
                """
                INSERT INTO adb_restore_state (
                    restore_id, device_serial, remote_path, archive_path,
                    size_bytes, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "r1",
                        dev.serial,
                        f"{media_root}/WhatsApp Images/IMG-PUSHED.jpg",
                        "Contacts/Alice/IMG-PUSHED.jpg",
                        len(b_pushed),
                        "pushed",
                        "2026-01-01T00:00:00Z",
                    ),
                    (
                        "r1",
                        dev.serial,
                        f"{media_root}/WhatsApp Images/IMG-FAILED.jpg",
                        "Contacts/Alice/IMG-FAILED.jpg",
                        len(b_failed),
                        "failed",
                        "2026-01-01T00:00:00Z",
                    ),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        _, _, _, restore_items = plan_restore(cfg, _make_logger())
        planned_remote = {item["remote_path"] for item in restore_items}
        assert planned_remote == {
            f"{media_root}/WhatsApp Images/IMG-MISMATCH.jpg",
            f"{media_root}/WhatsApp Images/IMG-PUSHED.jpg",
            f"{media_root}/WhatsApp Images/IMG-FAILED.jpg",
        }

    def test_exclude_sent_protects_mixed_from_me_and_unreferenced_sent_folder(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        b_mixed = b"MIXED-SENT-RECEIVED-001"
        b_sent_unref = b"UNREF-SENT-FOLDER-002"
        b_recv = b"PURE-RECEIVED-003"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[
                (1, 1, 0, "k1", 0, 1600000000000, 1, 0),
                (2, 1, 1, "k2", 0, 1600000000000, 1, 0),
                (3, 1, 0, "k3", 0, 1600000000000, 1, 0),
            ],
            media_rows=[
                (1, 1, "Media/WhatsApp Images/IMG-MIXED.jpg", "image/jpeg"),
                (2, 1, "Media/WhatsApp Images/IMG-MIXED.jpg", "image/jpeg"),
                (3, 1, "Media/WhatsApp Images/IMG-RECV.jpg", "image/jpeg"),
            ],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-MIXED.jpg",
                    "archive_path": "Contacts/Alice/IMG-MIXED.jpg",
                    "raw_bytes": b_mixed,
                },
                {
                    "original_path": "Media/WhatsApp Images/Sent/IMG-SENT-UNREF.jpg",
                    "archive_path": "Contacts/Alice/IMG-SENT-UNREF.jpg",
                    "raw_bytes": b_sent_unref,
                    "timestamp_ms": 1600000000000,
                },
                {
                    "original_path": "Media/WhatsApp Images/IMG-RECV.jpg",
                    "archive_path": "Contacts/Alice/IMG-RECV.jpg",
                    "raw_bytes": b_recv,
                },
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-MIXED.jpg", b_mixed)
        dev.put_file(f"{media_root}/WhatsApp Images/Sent/IMG-SENT-UNREF.jpg", b_sent_unref)
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-RECV.jpg", b_recv)

        cfg_path = tmp_path / "cfg.toml"
        cfg_path.write_text(
            f'[general]\narchive = "{archive_dir.as_posix()}"\ndry_run = true\n\n'
            '[sweep]\nolder_than = "1y"\nexclude_sent = true\n',
            encoding="utf-8",
        )
        plan = plan_sweep(load_config(str(cfg_path)), _make_logger())
        assert [c.original_path for c in plan.candidates] == ["Media/WhatsApp Images/IMG-RECV.jpg"]

    def test_null_message_media_chat_row_id_coalesced_from_message(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"NULL-MM-CHAT-ROW-ID-001"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/IMG-NULL-CID.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/IMG-NULL-CID.jpg",
                    "archive_path": "Contacts/Alice/IMG-NULL-CID.jpg",
                    "raw_bytes": raw_bytes,
                }
            ],
        )
        with sqlite3.connect(str(archive_dir / "msgstore.db")) as mconn:
            mconn.executescript(
                """
                DROP TABLE message_media;
                CREATE TABLE message_media (
                    message_row_id INTEGER PRIMARY KEY,
                    chat_row_id INTEGER,
                    file_path TEXT,
                    mime_type TEXT
                );
                INSERT INTO message_media (message_row_id, chat_row_id, file_path, mime_type)
                VALUES (1, NULL, 'Media/WhatsApp Images/IMG-NULL-CID.jpg', 'image/jpeg');
                """
            )
            mconn.commit()

        chats = list_archive_chats(str(archive_dir), None)
        assert len(chats) == 1
        assert chats[0].jid == "15550101@s.whatsapp.net"
        assert chats[0].media_count == 1

        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-NULL-CID.jpg", raw_bytes)

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir)))
        plan = plan_sweep(cfg, _make_logger())
        assert [c.original_path for c in plan.candidates] == [
            "Media/WhatsApp Images/IMG-NULL-CID.jpg"
        ]
        assert plan.candidates[0].chat_jid == "15550101@s.whatsapp.net"

    def test_dry_run_sweep_writes_skipped_report(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[],
            archive_files=[],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-UNARCHIVED.jpg", b"UNARCHIVED-BYTES")

        cfg_path = _write_cfg(tmp_path / "cfg.toml", archive_dir, dry_run=True)
        rc = run_cli(["sweep", "--config", str(cfg_path)])
        assert rc == 0

        reports = list(archive_dir.glob("unprotected_skipped_report_*.csv"))
        assert len(reports) == 1
        with reports[0].open("r", encoding="utf-8", newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 1
        assert rows[0]["reason"] == "not_in_archive"


class TestExecutorAndSweeperDbAuditFixes:
    def test_validate_remote_media_path_and_protected_folder(self):
        from wab_sweeper.executor import _is_protected_folder, _validate_remote_media_path

        root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        assert (
            _validate_remote_media_path(f"{root}/WhatsApp Images/IMG-001.jpg", root)
            == f"{root}/WhatsApp Images/IMG-001.jpg"
        )
        for bad in (
            "",
            root,
            f"{root}/../outside.jpg",
            f"{root}/WhatsApp Images/../../outside.jpg",
            f"{root}/WhatsApp Images/bad\x00name.jpg",
            f"{root}/WhatsApp Images/bad\nname.jpg",
            f"{root}/WhatsApp Images/bad\rname.jpg",
            f"{root}/WhatsApp Images/bad\x7fname.jpg",
            "/etc/passwd",
        ):
            assert _validate_remote_media_path(bad, root) is None
            assert _is_protected_folder(bad, root) is True

    def test_open_sweeper_db_explicit_transactions_and_finalize_quick_check(self, tmp_path: Path):
        from wab_sweeper.sweeper_db import finalize_sweeper_db

        conn = open_sweeper_db(str(tmp_path))
        try:
            assert conn.isolation_level is None
            finalize_sweeper_db(conn)
        finally:
            conn.close()

    def test_execute_undo_last_dry_run_does_not_create_db(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[],
            archive_files=[],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)

        res = execute_undo_last(str(archive_dir), None, 0, _make_logger(), dry_run=True)
        assert res["sweep_id"] is None
        assert res["candidate_count"] == 0
        assert not (archive_dir / ".wab-sweeper.db").exists()

    def test_execute_undo_last_reconciles_staged_rows_from_crashed_sweep(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        raw_old = b"OLD-SWEEP-FILE-001"
        raw_new = b"NEW-CRASHED-SWEEP-002"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[
                (1, 1, 0, "k1", 0, 1600000000000, 1, 0),
                (2, 1, 0, "k2", 0, 1600000000000, 1, 0),
            ],
            media_rows=[
                (1, 1, "Media/WhatsApp Images/OLD.jpg", "image/jpeg"),
                (2, 1, "Media/WhatsApp Images/NEW.jpg", "image/jpeg"),
            ],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/OLD.jpg",
                    "archive_path": "Contacts/Alice/OLD.jpg",
                    "raw_bytes": raw_old,
                },
                {
                    "original_path": "Media/WhatsApp Images/NEW.jpg",
                    "archive_path": "Contacts/Alice/NEW.jpg",
                    "raw_bytes": raw_new,
                },
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"

        # Seed an older completed sweep and a newer crashed sweep whose staged file is already gone
        conn = open_sweeper_db(str(archive_dir))
        try:
            conn.executemany(
                """
                INSERT INTO adb_sweep_state (
                    sweep_id, device_serial, remote_path, archive_path,
                    chat_jid, size_bytes, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        "sweep_old",
                        dev.serial,
                        f"{media_root}/WhatsApp Images/OLD.jpg",
                        "Contacts/Alice/OLD.jpg",
                        "15550101@s.whatsapp.net",
                        len(raw_old),
                        "deleted",
                        "2026-01-01T00:00:00Z",
                    ),
                    (
                        "sweep_new",
                        dev.serial,
                        f"{media_root}/WhatsApp Images/NEW.jpg",
                        "Contacts/Alice/NEW.jpg",
                        "15550101@s.whatsapp.net",
                        len(raw_new),
                        "staged",
                        "2026-01-02T00:00:00Z",
                    ),
                ],
            )
            conn.commit()
        finally:
            conn.close()

        # Dry-run reconciles in memory without mutating DB and targets sweep_new
        dry_res = execute_undo_last(str(archive_dir), None, 0, _make_logger(), dry_run=True)
        assert dry_res["sweep_id"] == "sweep_new"
        assert dry_res["candidate_count"] == 1

        # Execute reconciles staged -> deleted and restores NEW.jpg
        res = execute_undo_last(str(archive_dir), None, 0, _make_logger(), dry_run=False)
        assert res["sweep_id"] == "sweep_new"
        assert res["restored_count"] == 1
        assert dev.exists(f"{media_root}/WhatsApp Images/NEW.jpg")

    def test_execute_sweep_uses_batch_index_and_scopes_reconciliation(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        raw_bytes = b"INDEX-BATCH-TEST-001"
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
                }
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        dev.put_file(f"{media_root}/WhatsApp Images/IMG-001.jpg", raw_bytes)

        # Seed a staged row from a DIFFERENT config_hash; must NOT be marked 'deleted'
        conn = open_sweeper_db(str(archive_dir))
        try:
            create_sweep_batch(
                conn,
                "sweep_other_cfg",
                dev.serial,
                [
                    {
                        "remote_path": "/other/root/Media/WhatsApp Images/OTHER.jpg",
                        "archive_path": "Contacts/Alice/OTHER.jpg",
                        "chat_jid": "15550101@s.whatsapp.net",
                        "size_bytes": 100,
                    }
                ],
                "2026-01-01T00:00:00Z",
                config_hash="deadbeef00000000",
            )
        finally:
            conn.close()

        captured_scripts: list[str] = []
        orig_run = adb.run_adb_shell_script

        def spy_run(serial, script, logger):
            captured_scripts.append(script)
            return orig_run(serial, script, logger)

        monkeypatch.setattr(adb, "run_adb_shell_script", spy_run)

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir, dry_run=False)))
        plan = plan_sweep(cfg, _make_logger())
        res = execute_sweep(cfg, plan, _make_logger())
        assert res["deleted_count"] == 1
        assert any("printf 'OK\\t0\\n'" in s for s in captured_scripts)
        assert not any("printf 'OK\\t%s\\n' \"$p\"" in s for s in captured_scripts)

        with sqlite3.connect(str(archive_dir / ".wab-sweeper.db")) as check_conn:
            st = check_conn.execute(
                "SELECT status FROM adb_sweep_state WHERE sweep_id = 'sweep_other_cfg'"
            ).fetchone()
            assert st == ("failed",)

    def test_push_items_removes_partial_file_on_push_error_and_md5_mismatch(
        self, tmp_path: Path, monkeypatch
    ):
        local_file = tmp_path / "sample.jpg"
        data = b"GOOD-RESTORE-BYTES-123"
        local_file.write_bytes(data)

        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        remote_p = f"{media_root}/WhatsApp Images/sample.jpg"

        item = {
            "remote_path": remote_p,
            "archive_path": "Contacts/Alice/sample.jpg",
            "abs_archive_path": str(local_file),
            "size_bytes": len(data),
            "expected_md5": hashlib.md5(data).digest(),
            "exif_stamped": 0,
            "timestamp_ms": 1600000000000,
        }

        # 1. Push writes partial file then raises -> partial file must be cleaned
        def partial_push_fail(serial, local_path, rp, logger):
            dev.put_file(rp, b"PARTIAL")
            raise RuntimeError("usb drop during push")

        monkeypatch.setattr(adb, "push_file", partial_push_fail)
        with pytest.raises(RuntimeError, match="usb drop"):
            _push_items_to_device(
                dev.serial, media_root, str(tmp_path), [item], _make_logger(), None, None, None
            )
        assert not dev.exists(remote_p)

        # 2. Push succeeds with corrupt bytes -> MD5 mismatch cleans remote file
        def corrupt_push(serial, local_path, rp, logger):
            dev.put_file(rp, b"CORRUPT")

        monkeypatch.setattr(adb, "push_file", corrupt_push)
        with pytest.raises(RuntimeError, match="Post-push MD5 verification failed"):
            _push_items_to_device(
                dev.serial, media_root, str(tmp_path), [item], _make_logger(), None, None, None
            )
        assert not dev.exists(remote_p)

    def test_execute_restore_closes_stale_pending_entries(self, tmp_path: Path, monkeypatch):
        archive_dir = tmp_path / "archive"
        data = b"FRESH-RESTORE-001"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/FRESH.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/FRESH.jpg",
                    "archive_path": "Contacts/Alice/FRESH.jpg",
                    "raw_bytes": data,
                }
            ],
        )
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        stale_rp = f"{media_root}/WhatsApp Images/STALE.jpg"

        conn = open_sweeper_db(str(archive_dir))
        try:
            conn.execute(
                """
                INSERT INTO adb_restore_state (
                    restore_id, device_serial, remote_path, archive_path,
                    size_bytes, status, created_at
                ) VALUES (?, ?, ?, ?, ?, 'staged', ?)
                """,
                ("r_old", dev.serial, stale_rp, "Contacts/Alice/STALE.jpg", 10, "2026-01-01"),
            )
            conn.commit()
        finally:
            conn.close()

        cfg = load_config(str(_write_cfg(tmp_path / "cfg.toml", archive_dir, dry_run=False)))
        _, _, pkg, items = plan_restore(cfg, _make_logger())
        res = execute_restore(cfg, dev.serial, media_root, pkg, items, _make_logger())
        assert res["restored_count"] == 1

        with sqlite3.connect(str(archive_dir / ".wab-sweeper.db")) as check_conn:
            st = check_conn.execute(
                "SELECT status FROM adb_restore_state WHERE remote_path = ?",
                (stale_rp,),
            ).fetchone()
            assert st == ("failed",)

    def test_execute_undo_last_tries_multiple_copies_for_original_path(
        self, tmp_path: Path, monkeypatch
    ):
        archive_dir = tmp_path / "archive"
        data = b"MULTI-COPY-UNDO-001"
        create_synthetic_archive(
            archive_dir,
            contacts=[("15550101", "Alice", "Alice")],
            groups=[],
            jids=[(1, "15550101", "s.whatsapp.net")],
            chats=[(1, 1, None)],
            messages=[(1, 1, 0, "k1", 0, 1600000000000, 1, 0)],
            media_rows=[(1, 1, "Media/WhatsApp Images/DUP.jpg", "image/jpeg")],
            archive_files=[
                {
                    "original_path": "Media/WhatsApp Images/DUP.jpg",
                    "archive_path": "Contacts/Alice/dup_live.jpg",
                    "raw_bytes": data,
                },
                {
                    "original_path": "Media/WhatsApp Images/DUP.jpg",
                    "archive_path": "Contacts/Alice/dup_missing.jpg",
                    "raw_bytes": data,
                },
            ],
        )
        # Remove the recorded copy AND the second copy so only dup_live.jpg exists
        (archive_dir / "Contacts" / "Alice" / "dup_missing.jpg").unlink()
        dev = FakeAndroidDevice(tmp_path / "phone")
        install_fake_device(monkeypatch, dev)
        media_root = "/storage/emulated/0/Android/media/com.whatsapp/WhatsApp/Media"
        rp = f"{media_root}/WhatsApp Images/DUP.jpg"

        conn = open_sweeper_db(str(archive_dir))
        try:
            conn.execute(
                """
                INSERT INTO adb_sweep_state (
                    sweep_id, device_serial, remote_path, archive_path,
                    chat_jid, size_bytes, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'deleted', ?)
                """,
                (
                    "sweep_dup",
                    dev.serial,
                    rp,
                    "Contacts/Alice/dup_missing.jpg",
                    "15550101@s.whatsapp.net",
                    len(data),
                    "2026-01-01T00:00:00Z",
                ),
            )
            conn.commit()
        finally:
            conn.close()

        res = execute_undo_last(str(archive_dir), None, 0, _make_logger(), dry_run=False)
        assert res["restored_count"] == 1
        assert dev.read_bytes(rp) == data
