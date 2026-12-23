"""Unit tests for shared.toml_config (load_toml_with_path_fix)."""

from __future__ import annotations

import tomllib
from unittest.mock import patch

import pytest
from shared.toml_config import load_toml_with_path_fix

_PATH_KEYS = frozenset({"output", "wa_root", "archive", "log"})


class TestLoadTomlWithPathFix:
    def test_converts_backslashes_only_in_path_keys(self, tmp_path, capsys) -> None:
        cfg = tmp_path / "config.toml"
        cfg.write_text(
            '# Example comment: output = "C:\\comment\\path"\n'
            'output = "C:\\Users\\alice\\archive" # inline "C:\\keep\\me"\n'
            'password = "p@ss\\tword\\n"\n'
            'note = """line1\\nline2\\tkeep"""\n'
            "literal_path = 'C:\\literal\\keep'\n",
            encoding="utf-8",
        )

        result = load_toml_with_path_fix(str(cfg), path_keys=_PATH_KEYS)

        assert result["output"] == "C:/Users/alice/archive"
        assert result["password"] == "p@ss\tword\n"
        assert result["note"] == "line1\nline2\tkeep"
        assert result["literal_path"] == "C:\\literal\\keep"

        written = cfg.read_text(encoding="utf-8")
        assert '# Example comment: output = "C:\\comment\\path"' in written
        assert 'output = "C:/Users/alice/archive" # inline "C:\\keep\\me"' in written
        assert 'password = "p@ss\\tword\\n"' in written
        assert 'note = """line1\\nline2\\tkeep"""' in written
        assert "NOTE: Backslashes in paths" in capsys.readouterr().err

    def test_control_char_collision_only_rewrites_path_keys(self, tmp_path) -> None:
        cfg = tmp_path / "config.toml"
        cfg.write_text(
            'output = "C:\\temp\\new"\npassword = "tab\\there\\newline"\n',
            encoding="utf-8",
        )

        result = load_toml_with_path_fix(str(cfg), path_keys=_PATH_KEYS)

        assert result["output"] == "C:/temp/new"
        assert result["password"] == "tab\there\newline"
        assert 'password = "tab\\there\\newline"' in cfg.read_text(encoding="utf-8")

    def test_trailing_backslash_and_arrays_and_dotted_keys(self, tmp_path) -> None:
        cfg = tmp_path / "config.toml"
        cfg.write_text(
            'general.archive = "C:\\archive\\"\n'
            "wa_root = [\n"
            '    "C:\\wa\\first", # comment "C:\\stay"\n'
            '    "C:\\temp\\new",\n'
            "]\n",
            encoding="utf-8",
        )

        result = load_toml_with_path_fix(str(cfg), path_keys=_PATH_KEYS)

        assert result["general"]["archive"] == "C:/archive/"
        assert result["wa_root"] == ["C:/wa/first", "C:/temp/new"]
        assert '# comment "C:\\stay"' in cfg.read_text(encoding="utf-8")

    def test_multiline_string_under_path_key_not_rewritten(self, tmp_path) -> None:
        cfg = tmp_path / "config.toml"
        cfg.write_text('output = """C:\\Users\\alice"""\n', encoding="utf-8")

        with pytest.raises(tomllib.TOMLDecodeError):
            load_toml_with_path_fix(str(cfg), path_keys=_PATH_KEYS)

    def test_invalid_escape_in_non_path_key_not_rewritten(self, tmp_path) -> None:
        cfg = tmp_path / "config.toml"
        cfg.write_text(
            'output = "C:/valid"\npassword = "bad\\zscape"\n',
            encoding="utf-8",
        )

        with pytest.raises(tomllib.TOMLDecodeError):
            load_toml_with_path_fix(str(cfg), path_keys=_PATH_KEYS)

    def test_atomic_write_uses_os_replace_and_leaves_no_temp_files(self, tmp_path) -> None:
        cfg = tmp_path / "config.toml"
        cfg.write_text('output = "C:\\Users\\alice"\n', encoding="utf-8")

        real_replace = __import__("os").replace
        replaced: list[tuple[str, str]] = []

        def spy_replace(src: str, dst: str) -> None:
            replaced.append((src, dst))
            real_replace(src, dst)

        with patch("shared.toml_config.os.replace", side_effect=spy_replace):
            result = load_toml_with_path_fix(str(cfg), path_keys=_PATH_KEYS)

        assert result["output"] == "C:/Users/alice"
        assert len(replaced) == 1
        assert replaced[0][1] == str(cfg)
        assert list(tmp_path.iterdir()) == [cfg]

    def test_read_only_mount_warns_and_returns_parsed_config(self, tmp_path, capsys) -> None:
        cfg = tmp_path / "config.toml"
        original = 'output = "C:\\Users\\alice"\n'
        cfg.write_text(original, encoding="utf-8")

        with patch("shared.toml_config.os.replace", side_effect=PermissionError("read-only fs")):
            result = load_toml_with_path_fix(str(cfg), path_keys=_PATH_KEYS)

        assert result["output"] == "C:/Users/alice"
        assert cfg.read_text(encoding="utf-8") == original
        assert list(tmp_path.iterdir()) == [cfg]
        assert "WARNING:" in capsys.readouterr().err
