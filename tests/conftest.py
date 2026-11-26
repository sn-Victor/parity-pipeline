import shutil
from pathlib import Path

import pytest

from parity.sample import build_sample


@pytest.fixture(scope="session")
def sample_dir(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("sample")
    build_sample(out)
    return out


@pytest.fixture
def sample(sample_dir, tmp_path) -> Path:
    """A private copy, for tests that modify files."""
    dst = tmp_path / "sample"
    shutil.copytree(sample_dir, dst)
    return dst
