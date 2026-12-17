import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def make_zip(tmp_path):
    def build(files: dict[str, bytes | str], name: str = "chat.zip") -> Path:
        path = tmp_path / name
        with zipfile.ZipFile(path, "w") as zf:
            for member, data in files.items():
                zf.writestr(member, data.encode("utf-8") if isinstance(data, str) else data)
        return path

    return build


# 1x1 transparent PNG
TINY_PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360000002000001e221bc330000000049454e44ae426082"
)


def _line(d, t, who, text):
    return f"{d}, {t} - {who}: {text}\n"


def make_chat_db(tmp_path):
    """Build a synthetic neutral DB through the real importer.

    Returns ``(db_path, conn)``; media lives in ``<db dir>/chats_media``.
    Conversations: "Anna" (130 chat messages, many sharing a minute, special-character texts),
    "Weekend Crew" (group, ok + omitted attachments), "Quiet Room" (only a system event).
    """
    from shared.chat_store import init_db
    from wab_import.identity import add_identities, ensure_account
    from wab_import.importer import import_zips

    tmp_path = Path(tmp_path)
    db_path = tmp_path / "chats.db"
    conn = init_db(db_path)
    acc = ensure_account(conn)
    add_identities(conn, acc, ["Dora", "+39 333 1111111"])
    src = tmp_path / "src"
    src.mkdir(exist_ok=True)

    def build(name, files):
        path = src / name
        with zipfile.ZipFile(path, "w") as zf:
            for member, data in files.items():
                zf.writestr(member, data.encode("utf-8") if isinstance(data, str) else data)
        return path

    special = {
        10: "it was 100% sure",
        11: "file a_b here",
        12: 'she said "x" twice',
        13: "nice 🙂 done",
        14: "plain a b text",
    }
    anna = "13/05/2023, 09:00 - Messages are end-to-end encrypted.\n"
    for i in range(130):
        who = "Anna" if i % 2 == 0 else "Dora"
        # three consecutive messages share each minute; the 50-message page boundary splits one
        anna += _line("14/05/2023", f"10:{(i + 1) // 3:02d}", who, special.get(i, f"message {i}"))
    anna += "14/05/2023, 12:00 - Anna changed their phone number\n"

    crew = "15/05/2023, 08:00 - Anna created group Weekend Crew\n"
    crew += _line("15/05/2023", "08:01", "Anna", "hello all")
    crew += _line("15/05/2023", "08:02", "Bob", "hi")
    crew += _line("15/05/2023", "08:03", "Carla", "hey")
    crew += _line("15/05/2023", "08:04", "Dora", "welcome")
    crew += _line("15/05/2023", "08:05", "Bob", "pic.png (file attached)")
    crew += _line("15/05/2023", "08:06", "Carla", "<Media omitted>")

    quiet = "16/05/2023, 07:00 - Messages are end-to-end encrypted.\n"

    zips = [
        build("WhatsApp Chat with Anna.zip", {"_chat.txt": anna}),
        build("WhatsApp Chat with Weekend Crew.zip", {"_chat.txt": crew, "pic.png": TINY_PNG}),
        build("WhatsApp Chat with Quiet Room.zip", {"_chat.txt": quiet}),
    ]
    results = import_zips(conn, acc, zips, tmp_path / "chats_media")
    assert all(r.ok for r in results), results
    return db_path, conn


@pytest.fixture
def chat_db(tmp_path):
    db_path, conn = make_chat_db(tmp_path)
    yield db_path, conn
    conn.close()
