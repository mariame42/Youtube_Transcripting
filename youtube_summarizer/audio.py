"""Audio acquisition, normalisation and chunking for the speech-recognition tier.

Three jobs:

1. Pull the audio-only stream with yt-dlp (no video bytes -- a 90 minute talk is
   tens of MB of Opus, not gigabytes of H.264).
2. Normalise to 16 kHz mono, which is what every Whisper-family model consumes
   internally anyway, and encode as FLAC: lossless, and about half the size of
   the equivalent WAV.
3. Split into overlapping chunks so long videos fit inside provider upload
   limits (Groq caps direct uploads at 25 MB on the free tier) and so a single
   failure costs one chunk rather than the whole run.

On chunk boundaries: a hard cut lands mid-word roughly whenever it lands. Each
chunk therefore starts ``overlap`` seconds before its nominal boundary, and when
the results are stitched back together half the overlap is trimmed from each
side of the seam. The word that got cut is complete in exactly one chunk, and no
text is duplicated.
"""

from __future__ import annotations

import logging
import math
import re
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .config import AudioConfig
from .errors import AudioAcquisitionFailed, DependencyMissing
from .youtube import classify_unavailability, ytdlp_js_options

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# ffmpeg discovery
# --------------------------------------------------------------------------- #


def resolve_ffmpeg(config: AudioConfig) -> str:
    """Locate an ffmpeg binary: explicit path, then ``PATH``, then a pip wheel.

    The ``imageio-ffmpeg`` fallback matters for environments without root, where
    ``apt install ffmpeg`` is not an option -- it ships a static build.
    """
    if config.ffmpeg_path:
        if Path(config.ffmpeg_path).exists():
            return config.ffmpeg_path
        raise DependencyMissing(f"FFMPEG_PATH points at {config.ffmpeg_path}, which does not exist")

    found = shutil.which("ffmpeg")
    if found:
        return found

    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover - depends on optional extra
        pass

    raise DependencyMissing(
        "ffmpeg was not found. Install it with `sudo apt install ffmpeg`, or "
        "`pip install imageio-ffmpeg` for a no-root static build, or set "
        "FFMPEG_PATH."
    )


_DURATION = re.compile(r"Duration:\s*(\d+):(\d\d):(\d\d(?:\.\d+)?)")

#: Reading a container header should take well under a second.
_PROBE_TIMEOUT_S = 30.0


def _transcode_timeout(audio_seconds: float) -> float:
    """Wall-clock ceiling for an ffmpeg transcode of ``audio_seconds`` of audio.

    ffmpeg decodes far faster than real time, so a generous multiple of the
    clip length still catches a genuinely wedged process while never firing on
    slow-but-working hardware.
    """
    return max(120.0, audio_seconds * 2.0)


def probe_duration(path: Path, ffmpeg: str) -> float | None:
    """Read a media file's duration using ffmpeg itself.

    Deliberately avoids ffprobe: the ``imageio-ffmpeg`` wheel ships ffmpeg only,
    so depending on ffprobe would break the no-root install path.
    """
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(path)],
            capture_output=True,
            text=True,
            check=False,
            # Reading a container header is a seconds-scale operation; anything
            # longer means ffmpeg is wedged, not working.
            timeout=_PROBE_TIMEOUT_S,
        )
    except subprocess.TimeoutExpired:
        logger.warning("ffmpeg timed out probing the duration of %s", path.name)
        return None
    # `ffmpeg -i` with no output file always exits non-zero; the duration is in
    # the banner it prints to stderr on the way out.
    match = _DURATION.search(result.stderr)
    if not match:
        return None
    hours, minutes, seconds = match.groups()
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


# --------------------------------------------------------------------------- #
# Download
# --------------------------------------------------------------------------- #


class DownloadTimeout(AudioAcquisitionFailed):
    """The audio download exceeded ``AUDIO_DOWNLOAD_TIMEOUT_S``.

    Recoverable rather than fatal: it describes the network, not the video.
    """

    code = "download_timeout"


def _deadline_hook(budget_s: float, video_id: str):
    """A yt-dlp progress hook that aborts once ``budget_s`` has elapsed."""
    deadline = time.monotonic() + budget_s

    def hook(status: dict) -> None:
        if status.get("status") == "finished":
            return
        if time.monotonic() > deadline:
            raise DownloadTimeout(
                f"Audio download for {video_id} exceeded {budget_s:.0f}s and was "
                f"abandoned. Raise AUDIO_DOWNLOAD_TIMEOUT_S if this is expected "
                f"for very long videos on a slow connection."
            )

    return hook


@dataclass
class AudioFile:
    path: Path
    duration_s: float


def download_audio(video_id: str, work_dir: Path, config: AudioConfig) -> AudioFile:
    """Download the audio-only stream and normalise it to 16 kHz mono FLAC.

    yt-dlp is the compliant-ish option here but not a reliable one from a server:
    YouTube bot-gates anonymous requests from datacenter ranges, and as of
    December 2026 the project's own maintainers consider the PO-token provider
    plugins broken for that gate. Cookies from a signed-in browser
    (``YOUTUBE_COOKIES_FILE``) or a residential egress are what actually get
    through. In production, paying a transcript provider to do this is both
    cheaper and less fragile than maintaining the workaround -- which is exactly
    why this is tier 3 and not tier 1.

    :raises DependencyMissing: if yt-dlp or ffmpeg is unavailable.
    :raises AudioAcquisitionFailed: if the stream could not be downloaded.
    :raises FatalVideoError: if YouTube gave a definitive negative answer.
    """
    try:
        import yt_dlp
    except ImportError as exc:
        raise DependencyMissing(
            "yt-dlp is required for the speech recognition tier (`pip install yt-dlp`)"
        ) from exc

    ffmpeg = resolve_ffmpeg(config)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_stem = work_dir / f"{video_id}"

    options: dict = {
        "format": "bestaudio/best",
        "outtmpl": f"{output_stem}.%(ext)s",
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 30,
        "retries": 3,
        # Point at the binary itself, not its directory: the imageio-ffmpeg
        # wheel names its build `ffmpeg-linux-x86_64-<version>`, and yt-dlp
        # only looks for a file called exactly `ffmpeg` inside a directory.
        # Given a file it matches `ffmpeg` as a substring and uses it directly.
        "ffmpeg_location": ffmpeg,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": config.audio_format,
            }
        ],
        # Normalise once, here, so every ASR backend gets identical input.
        "postprocessor_args": {"extractaudio": ["-ac", "1", "-ar", str(config.sample_rate)]},
    }
    options.update(ytdlp_js_options())
    if config.cookies_file:
        options["cookiefile"] = config.cookies_file
    if config.cookies_from_browser:
        options["cookiesfrombrowser"] = (config.cookies_from_browser,)

    # yt-dlp has no wall-clock ceiling of its own: `socket_timeout` only bounds
    # individual reads, so a stream that keeps trickling bytes can stall a run
    # indefinitely. A progress hook is the one place yt-dlp hands control back
    # mid-download, so the budget is enforced from there.
    options["socket_timeout"] = min(30.0, config.download_timeout_s)
    options["progress_hooks"] = [_deadline_hook(config.download_timeout_s, video_id)]

    logger.info("Downloading audio for %s (budget %.0fs)", video_id, config.download_timeout_s)
    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(f"https://www.youtube.com/watch?v={video_id}", download=True)
    except DownloadTimeout:
        raise
    except Exception as exc:
        classified = classify_unavailability(str(exc))
        if classified is not None:
            raise classified from exc
        raise AudioAcquisitionFailed(
            f"Could not download audio for {video_id}: {_first_line(exc)}"
        ) from exc

    path = _find_downloaded(work_dir, video_id, config.audio_format)
    if path is None:
        raise AudioAcquisitionFailed(
            f"yt-dlp reported success but produced no {config.audio_format} file"
        )

    duration = (info or {}).get("duration") or probe_duration(path, ffmpeg)
    if not duration:
        raise AudioAcquisitionFailed(f"Could not determine the duration of {path.name}")

    logger.info(
        "Audio ready: %s (%.1f MB, %.1f min)",
        path.name,
        path.stat().st_size / 1e6,
        duration / 60,
    )
    return AudioFile(path=path, duration_s=float(duration))


def _find_downloaded(work_dir: Path, video_id: str, extension: str) -> Path | None:
    exact = work_dir / f"{video_id}.{extension}"
    if exact.exists():
        return exact
    # yt-dlp occasionally keeps the source container's extension.
    matches = sorted(work_dir.glob(f"{video_id}.*"))
    return matches[0] if matches else None


# --------------------------------------------------------------------------- #
# Chunking
# --------------------------------------------------------------------------- #


def decode_pcm(path: Path, config: AudioConfig):
    """Decode an audio file to a mono float32 numpy array for local inference.

    faster-whisper will happily open a file itself, but it does so through PyAV,
    and that dependency is a moving target -- PyAV 19 dropped the
    ``metadata_errors`` argument faster-whisper 1.2 passes to ``av.open``, which
    breaks decoding outright. We already require ffmpeg and already normalise
    everything to 16 kHz mono, so decoding here instead removes a fragile
    transitive dependency and skips a redundant resample.

    Returns a ``numpy.ndarray`` of float32 samples in [-1, 1].
    """
    import numpy as np

    ffmpeg = resolve_ffmpeg(config)
    try:
        result = subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                str(path),
                "-f",
                "f32le",  # raw 32-bit float samples, which is what the model wants
                "-ac",
                "1",
                "-ar",
                str(config.sample_rate),
                "-",
            ],
            capture_output=True,
            check=False,
            # Runs once per chunk, so a wedged decode here stalls the whole video.
            timeout=_transcode_timeout(probe_duration(path, ffmpeg) or config.chunk_seconds),
        )
    except subprocess.TimeoutExpired as exc:
        raise AudioAcquisitionFailed(f"ffmpeg timed out decoding {path.name}") from exc
    if result.returncode != 0:
        raise AudioAcquisitionFailed(
            f"ffmpeg could not decode {path.name}: {result.stderr.decode(errors='replace')[:300]}"
        )
    return np.frombuffer(result.stdout, dtype=np.float32)


@dataclass
class AudioChunk:
    """One slice of audio, plus where it sits on the original timeline."""

    path: Path
    index: int
    #: Absolute start of this chunk's audio, including the overlap lead-in.
    start_s: float
    duration_s: float
    #: Absolute time before which this chunk's output should be discarded,
    #: because the previous chunk already covered it.
    keep_from_s: float
    #: Absolute time after which this chunk's output should be discarded,
    #: because the next chunk covers it.
    keep_until_s: float


def plan_chunks(duration_s: float, config: AudioConfig) -> list[tuple[float, float, float, float]]:
    """Compute chunk boundaries without touching any files.

    Returns ``(start, length, keep_from, keep_until)`` tuples in seconds, where
    ``[start, start + length)`` is the audio the chunk contains and
    ``[keep_from, keep_until)`` is the slice of the timeline it is responsible
    for. Split out from :func:`split_audio` so the arithmetic is testable
    without ffmpeg.

    Chunk *k* holds ``[k * stride, k * stride + chunk]`` with
    ``stride = chunk - overlap``, so consecutive chunks share exactly ``overlap``
    seconds of audio. Each shared region is then split down the middle: chunk
    *k* keeps up to ``(k + 1) * stride + overlap / 2`` and chunk *k + 1* takes
    over from there. The keep-windows therefore tile the timeline exactly once
    -- no gap at a seam, no sentence transcribed twice.
    """
    chunk = max(config.chunk_seconds, 30.0)
    # An overlap at or above the chunk length would make the stride zero or
    # negative and the loop would never advance.
    overlap = max(min(config.overlap_seconds, chunk / 4), 0.0)
    half = overlap / 2

    if duration_s <= chunk:
        return [(0.0, duration_s, 0.0, duration_s)]

    stride = chunk - overlap
    count = math.ceil((duration_s - chunk) / stride) + 1
    #: Avoid a final sliver of a chunk: providers bill a minimum per request
    #: (10 s on Groq) and a 3 second clip gives a model no context to work with.
    min_tail = min(chunk, max(30.0, overlap * 2))

    plan: list[tuple[float, float, float, float]] = []
    for index in range(count):
        start = index * stride
        end = min(start + chunk, duration_s)
        if index == count - 1 and (end - start) < min_tail:
            # Extend the last chunk backwards rather than forwards; it already
            # ends at the end of the audio. Its keep-window is unaffected, so
            # the extra audio is context only.
            start = max(0.0, end - min_tail)

        keep_from = 0.0 if index == 0 else index * stride + half
        keep_until = (
            duration_s if index == count - 1 else min((index + 1) * stride + half, duration_s)
        )
        plan.append((start, end - start, keep_from, keep_until))

    return plan


def split_audio(audio: AudioFile, work_dir: Path, config: AudioConfig) -> list[AudioChunk]:
    """Cut ``audio`` into overlapping chunks, or return it whole if it is short.

    Re-encodes rather than stream-copies: FLAC frame boundaries do not line up
    with arbitrary timestamps, and a stream copy would shift the cut by up to a
    frame, which then shows up as drifting timestamps.
    """
    plan = plan_chunks(audio.duration_s, config)
    if len(plan) == 1:
        return [
            AudioChunk(
                path=audio.path,
                index=0,
                start_s=0.0,
                duration_s=audio.duration_s,
                keep_from_s=0.0,
                keep_until_s=audio.duration_s,
            )
        ]

    ffmpeg = resolve_ffmpeg(config)
    chunk_dir = work_dir / "chunks"
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunks: list[AudioChunk] = []

    logger.info(
        "Splitting %.1f min of audio into %d chunks of %.0fs (%.0fs overlap)",
        audio.duration_s / 60,
        len(plan),
        config.chunk_seconds,
        config.overlap_seconds,
    )

    for index, (start, length, keep_from, keep_until) in enumerate(plan):
        out_path = chunk_dir / f"{audio.path.stem}_{index:03d}.{config.audio_format}"
        command = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            # -ss *before* -i is an input seek: ffmpeg jumps straight to the
            # offset instead of decoding and discarding everything before it,
            # which for a 10th chunk of a 2 hour file is the difference between
            # a second and a minute.
            "-ss",
            f"{start:.3f}",
            "-t",
            f"{length:.3f}",
            "-i",
            str(audio.path),
            "-ac",
            "1",
            "-ar",
            str(config.sample_rate),
            str(out_path),
        ]
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                check=False,
                timeout=_transcode_timeout(length),
            )
        except subprocess.TimeoutExpired as exc:
            raise AudioAcquisitionFailed(
                f"ffmpeg timed out cutting chunk {index} after {_transcode_timeout(length):.0f}s"
            ) from exc
        if result.returncode != 0 or not out_path.exists():
            raise AudioAcquisitionFailed(
                f"ffmpeg failed to cut chunk {index}: {result.stderr.strip()[:300]}"
            )
        chunks.append(
            AudioChunk(
                path=out_path,
                index=index,
                start_s=start,
                duration_s=length,
                keep_from_s=keep_from,
                keep_until_s=keep_until,
            )
        )

    return chunks


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    return text.splitlines()[0] if text else type(exc).__name__
