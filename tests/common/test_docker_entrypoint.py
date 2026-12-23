"""Tests for docker-entrypoint.sh invariants (LF endings, HOME reset, and PUID ownership)."""

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ENTRYPOINT = _REPO_ROOT / "docker-entrypoint.sh"


def test_docker_entrypoint_uses_lf_line_endings() -> None:
    raw = _ENTRYPOINT.read_bytes()
    assert b"\r\n" not in raw, "docker-entrypoint.sh must use LF line endings for Linux containers"


def test_docker_entrypoint_guards_root_and_chowns_home_for_custom_puid() -> None:
    text = _ENTRYPOINT.read_text(encoding="utf-8")
    assert 'if [ "$puid" -ne 0 ]; then' in text
    assert 'export HOME="/home/wab"' in text
    assert 'chown "$puid:$pgid" /home/wab' in text
