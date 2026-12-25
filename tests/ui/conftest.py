"""Pytest configuration and fixtures for local UI/UX browser testing."""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
import urllib.request
from collections.abc import Generator
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from wab_viewer.main import create_app

from .cdp_driver import CDPSession, find_free_port, launch_browser_session

# Locate generate_demo_output.py from Extras
_DEMO_SCRIPT = REPO_ROOT / "Extras" / "generate_demo_output.py"


@pytest.fixture(scope="session")
def ui_demo_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Generate a clean, privacy-safe synthetic WhatsApp archive for UI tests."""
    if not _DEMO_SCRIPT.is_file():
        pytest.skip(f"UI tests require {_DEMO_SCRIPT}, which is local-only and not tracked in git.")

    _spec = importlib.util.spec_from_file_location("generate_demo_output", _DEMO_SCRIPT)
    if _spec is None or _spec.loader is None:
        raise ImportError(f"Cannot load demo generator from {_DEMO_SCRIPT}")
    _demo_mod = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(_demo_mod)

    temp_dir = tmp_path_factory.mktemp("ui_demo_data")
    out_dir = temp_dir / "Demo Output"
    logger = _demo_mod.configure_logger("ui_test_demo")
    _demo_mod.generate_demo(out_dir, logger, False)
    return out_dir


@pytest.fixture(scope="session")
def ui_server_url(ui_demo_dir: Path) -> Generator[str, None, None]:
    """Start the chat viewer Flask application on an ephemeral port."""
    port = find_free_port()
    app = create_app(ui_demo_dir, rescan=True)
    app.config["TESTING"] = True

    server_thread = threading.Thread(
        target=lambda: app.run(port=port, use_reloader=False),
        daemon=True,
    )
    server_thread.start()

    base_url = f"http://127.0.0.1:{port}"

    # Wait for server readiness
    ready = False
    for _ in range(30):
        try:
            with urllib.request.urlopen(f"{base_url}/api/chats", timeout=1.0) as resp:
                if resp.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.1)

    if not ready:
        raise RuntimeError(f"Chat viewer server failed to become ready at {base_url}")

    yield base_url


@pytest.fixture(scope="session")
def browser(
    ui_server_url: str, tmp_path_factory: pytest.TempPathFactory
) -> Generator[CDPSession, None, None]:
    """Launch a headless Edge/Chrome browser connected via CDP for the test session."""
    cdp_port = find_free_port()
    profile_dir = tmp_path_factory.mktemp("browser_profile") / f"edge_{cdp_port}"
    session = launch_browser_session(
        ui_server_url,
        profile_dir,
        cdp_port,
        30,
        0.2,
    )
    yield session
    session.close()


@pytest.fixture(autouse=True)
def reset_ui_state(browser: CDPSession) -> Generator[None, None, None]:
    """Ensure modals and panels are closed after each test."""
    yield
    browser.evaluate(
        """
        (() => {
            const setClose = document.getElementById('settings-close');
            if (setClose) setClose.click();
            const galClose = document.getElementById('media-gallery-close');
            if (galClose) galClose.click();
            const infoClose = document.getElementById('chat-info-close');
            if (infoClose) infoClose.click();
            const detailsPopup = document.getElementById('msg-details-popup');
            if (detailsPopup) detailsPopup.classList.remove('visible');
            const lbClose = document.querySelector('#img-lightbox .lb-close');
            if (lbClose) lbClose.click();
            const gsClose = document.getElementById('global-stats-close-btn');
            if (gsClose) gsClose.click();
            const csClose = document.getElementById('chat-stats-close-btn');
            if (csClose) csClose.click();
            const contactsClose = document.getElementById('contacts-close-btn');
            if (contactsClose) contactsClose.click();
        })()
        """,
        3.0,
    )


@pytest.fixture(scope="session")
def screenshot_dir() -> Path:
    """Directory for saving UI/UX visual validation screenshot artifacts."""
    out_dir = REPO_ROOT / ".test_artifacts" / "screenshots"
    out_dir.mkdir(parents=True, exist_ok=True)
    return out_dir


def open_group_chat_in_browser(browser: CDPSession, timeout: float) -> str:
    """Wait for chat list, click the target group chat, and wait for messages to load."""
    js_code = """
    (async () => {
        const loading = document.getElementById('chat-loading');
        const preferred = document.querySelector('.chat-item[data-type="group"][data-id="2"]');
        if (preferred && preferred.classList.contains('active') && loading && loading.style.display === 'none') {
            return preferred.querySelector('.chat-name')?.textContent || '';
        }
        const active = !preferred ? document.querySelector('.chat-item.active[data-type="group"]') : null;
        if (active && loading && loading.style.display === 'none') {
            return active.querySelector('.chat-name')?.textContent || '';
        }
        for (let i = 0; i < 200; i++) {
            const item =
                document.querySelector('.chat-item[data-type="group"][data-id="2"]') ||
                document.querySelector('.chat-item[data-type="group"]');
            if (item) {
                const name = item.querySelector('.chat-name')?.textContent || '';
                item.click();
                await new Promise(r => setTimeout(r, 100));

                for (let j = 0; j < 80; j++) {
                    await new Promise(r => setTimeout(r, 50));
                    if (loading && loading.style.display === 'none') {
                        await new Promise(r => setTimeout(r, 150));
                        return name;
                    }
                }
                return name;
            }
            await new Promise(r => setTimeout(r, 100));
        }
        return '';
    })()
    """
    res = browser.evaluate(js_code, timeout)
    if not isinstance(res, str) or not res:
        raise RuntimeError("Failed to find or open a group chat in the browser.")
    return res


def open_chat_by_id(browser: CDPSession, chat_id: str, timeout: float) -> str:
    """Wait for chat list, click chat matching data-id, and wait for messages to load."""
    js_code = f"""
    (async () => {{
        for (let i = 0; i < 200; i++) {{
            const item = document.querySelector('.chat-item[data-id="{chat_id}"]');
            if (item) {{
                const name = item.querySelector('.chat-name')?.textContent || '';
                const loading = document.getElementById('chat-loading');
                const alreadyActive = item.classList.contains('active') && loading && loading.style.display === 'none';
                if (alreadyActive) {{
                    return name;
                }}
                item.click();
                for (let j = 0; j < 160; j++) {{
                    await new Promise(r => setTimeout(r, 50));
                    if (loading && loading.style.display === 'none') {{
                        await new Promise(r => setTimeout(r, 150));
                        return name;
                    }}
                }}
                return '';
            }}
            await new Promise(r => setTimeout(r, 100));
        }}
        return '';
    }})()
    """
    res = browser.evaluate(js_code, timeout)
    if not isinstance(res, str) or not res:
        raise RuntimeError(f"Failed to find or open chat id '{chat_id}' in the browser.")
    return res


def set_viewport_size(session: CDPSession, width: int, height: int) -> None:
    """Resize the headless browser viewport via CDP Emulation."""
    req_id = session._next_id
    session._next_id += 1
    session.ws.send_json(
        {
            "id": req_id,
            "method": "Emulation.setDeviceMetricsOverride",
            "params": {
                "width": width,
                "height": height,
                "deviceScaleFactor": 1,
                "mobile": False,
            },
        }
    )
    deadline = time.time() + 5.0
    while time.time() < deadline:
        msg = session.ws.recv_json(1.0)
        if msg.get("id") == req_id:
            return
    raise TimeoutError("Timed out setting CDP viewport size")
