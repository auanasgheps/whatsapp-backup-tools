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
