import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
for path in (str(ROOT), str(HERE)):
    if path not in sys.path:
        sys.path.insert(0, path)

import fakes  # noqa: E402


@pytest.fixture(autouse=True)
def _reset_fakes():
    fakes.INSTANCES.clear()
    yield