"""The Python examples in the documentation must run."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import honest_bt

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize("name", ["README.md", "docs/api.md"])
def test_python_examples_run(name: str) -> None:
    blocks = re.findall(r"```python\n(.*?)```", (ROOT / name).read_text(), re.DOTALL)
    assert blocks
    exec("\n".join(blocks), {"__name__": "docs"})


def test_api_page_mentions_every_public_name() -> None:
    text = (ROOT / "docs" / "api.md").read_text()
    missing = [n for n in honest_bt.__all__ if n not in text and n != "__version__"]
    assert missing == []
