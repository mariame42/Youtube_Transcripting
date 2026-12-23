"""Shared test fixtures.

The whole suite is offline by default. The metadata probe is the one piece of
the chain that reaches the network without a source asking it to, so it is
stubbed out globally; tests that care about probe behaviour opt back in with
the ``patch_probe`` fixture.
"""

from __future__ import annotations

import pytest

import youtube_summarizer.pipeline as pipeline_module
from youtube_summarizer.models import VideoMetadata


@pytest.fixture(autouse=True)
def isolated_cache(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Keep every test out of the repository's real cache directory.

    Without this the suite shares one cache keyed by video id, and since every
    test uses the same id, the first result is served to all the others -- which
    is how this fixture came to exist. Worse, the fake transcripts the tests
    build were written into the repository's real cache under a real video id.

    Patching ``CacheConfig`` does not work: dataclass defaults are baked into the
    generated ``__init__``, so a later attribute patch is ignored. The pipeline's
    ``Cache`` is replaced instead. Caching is off by default so existing tests
    exercise the chain; cache tests construct their own.
    """

    def _inert(directory, **kwargs):
        return _RealCache(tmp_path / "cache", **{**kwargs, "enabled": False})

    _RealCache = pipeline_module.Cache
    monkeypatch.setattr(pipeline_module, "Cache", _inert)
    return tmp_path / "cache"


@pytest.fixture(autouse=True)
def offline_probe(monkeypatch: pytest.MonkeyPatch):
    """Stop :func:`probe_video` from contacting YouTube during tests."""

    def _stub(video_id: str, audio_config=None) -> VideoMetadata:
        return VideoMetadata(video_id=video_id, title="Stub", duration_s=600.0)

    monkeypatch.setattr(pipeline_module, "probe_video", _stub)
    return _stub


@pytest.fixture
def patch_probe(monkeypatch: pytest.MonkeyPatch):
    """Replace the probe with a caller-supplied implementation."""

    def _install(fn):
        monkeypatch.setattr(pipeline_module, "probe_video", fn)
        return fn

    return _install
