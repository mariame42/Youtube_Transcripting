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
