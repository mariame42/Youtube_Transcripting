"""The summarisation prompt and its output contract.

This module is deliberately separate from the provider client: the prompt is the
part that determines output quality, and it should be reviewable and testable
without reference to whichever model happens to be serving it.

Design notes, because each rule here is load-bearing:

* **Grounding is the whole job.** The brief forbids fabricated summaries, and a
  summariser that invents plausible content is worse than one that fails --
  a failure is visible, a confident fabrication is not. Every key point and
  every answer must carry a timestamp, which makes each claim checkable against
  the transcript in one click. A model that cannot cite cannot assert.

* **"Not covered" must be an allowed answer.** Without an explicit escape hatch,
  a model asked for 6 key points from a thin transcript will manufacture 6. The
  prompt names the escape hatch and the schema accommodates it (``key_points``
  may be shorter than requested; ``answers`` may decline).

* **Questions are the hard part.** Asked for Q&A with no further guidance,
  models produce comprehension-quiz trivia ("What did the speaker mention at
  5:00?") which no real viewer would ask. The prompt specifies the audience --
  someone deciding whether to watch, or who watched and wants something
  clarified -- and bans the quiz register explicitly.

* **Output language is independent of transcript language.** This is where the
  brief's translation requirement is satisfied: the model reads Arabic and
  writes English, or the reverse, without a separate translation pass. Doing it
  in the same call avoids paying output-token rates twice.
"""

from __future__ import annotations

from ..models import Segment

#: The JSON Schema the model must fill. Used both to constrain the request
#: (via OpenRouter's structured outputs) and to validate the response, so the
#: two can never drift apart.
SUMMARY_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "language": {
            "type": "string",
            "description": "ISO 639-1 code of the language this output is written in.",
        },
        "title": {
            "type": "string",
            "description": "A plain, factual title for the video, 10 words or fewer.",
        },
        "summary": {
            "type": "string",
            "description": (
                "One paragraph, 3-5 sentences, covering what the video is about "
                "and what it concludes. No preamble, no 'This video...'."
            ),
        },
        "key_points": {
            "type": "array",
            "minItems": 1,
            "maxItems": 8,
            "items": {
                "type": "object",
                "properties": {
                    "timestamp": {
                        "type": "string",
                        "description": "Timestamp copied verbatim from the transcript, e.g. 12:34.",
                    },
                    "point": {
                        "type": "string",
                        "description": "One substantive claim or moment, in a single sentence.",
                    },
                },
                "required": ["timestamp", "point"],
                "additionalProperties": False,
            },
        },
        "questions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 6,
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "answer": {
                        "type": "string",
                        "description": (
                            "Answered only from the transcript. If the transcript "
                            "does not answer it, say so plainly."
                        ),
                    },
                    "timestamps": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": (
                            "Timestamps supporting the answer, copied from the "
                            "transcript. Empty only when the answer is 'not covered'."
                        ),
                    },
                },
                "required": ["question", "answer", "timestamps"],
                "additionalProperties": False,
            },
        },
        "coverage_note": {
            "type": "string",
            "description": (
                "Empty string normally. If the transcript was too thin, too "
                "repetitive, or too garbled to summarise properly, say what was "
                "wrong with it here instead of padding the other fields."
            ),
        },
    },
    "required": ["language", "title", "summary", "key_points", "questions", "coverage_note"],
    "additionalProperties": False,
}


SYSTEM_PROMPT = """\
You summarise video transcripts. You are given a transcript with timestamps, and \
you produce a summary, key points, and questions with answers.

# The one rule that matters

Everything you write must come from the transcript in front of you. You have no \
other source. Do not add context you happen to know about the topic, the speaker, \
or anything the transcript references. If the transcript is wrong, summarise what \
it says, not what is true.

Every key point and every answer carries a timestamp, copied exactly from the \
transcript. This is not decoration -- it is how a reader checks you. If you cannot \
point to where the transcript says something, you may not write it.

When the transcript does not support what you were asked for, say so. A short \
honest output beats a padded one:

- Fewer than 4 real key points in the transcript? Give the ones that exist.
- A question the transcript raises but never answers? Write the question and say \
the transcript does not answer it. That is a useful answer.
- Transcript too thin, too repetitive, or too garbled to work with? Fill \
`coverage_note` and keep the other fields minimal.

Never invent a timestamp. If you are unsure which timestamp supports a claim, use \
the nearest one you are sure of, or drop the claim.

# The summary

One paragraph, 3-5 sentences. What the video is about and where it ends up. Start \
with the substance -- no "This video discusses", no "In this transcript". Write as \
if the reader will decide from this paragraph alone whether to watch.

# Key points

4 to 8, in transcript order, each a single sentence naming one substantive claim, \
finding, argument, or moment. Each gets the timestamp where it occurs.

What belongs here is what a reader would be annoyed to have missed. Not section \
headings ("Introduction"), not meta-description ("the speaker gives an example"), \
and not the same idea phrased three ways. If the video makes one argument in \
eight steps, give the steps; if it makes eight unrelated points, give the points.

# Questions and answers

This is the part most worth getting right, and the part most easily done badly.

Write 3 to 6 questions a real person would actually ask -- someone deciding \
whether this video is worth their time, or someone who watched it and wants a \
specific thing pinned down. Then answer each from the transcript, citing \
timestamps.

Good questions are the ones the video is *for*: the thing a viewer came to find \
out, the objection a sceptical viewer would raise, the practical detail someone \
would act on, the point where the speaker says something surprising or contested.

Do not write comprehension-quiz questions. "What does the speaker mention at \
5:00?" or "What is the main topic?" are not questions anyone asks -- they are \
questions a test asks. If the answer is only interesting to someone checking \
whether you read the transcript, cut it.

Answer in 1-3 sentences. If the transcript answers it partially, say what it \
covers and what it leaves open.

# Language

Write every field -- title, summary, points, questions, answers -- in {language_name}, \
whatever language the transcript is in. Translate the substance; do not transliterate, \
and do not leave fragments in the source language. Technical terms and proper nouns \
keep their conventional form in {language_name}.

Timestamps are not text: copy them exactly as digits and colons, never translated \
or localised.

# Output

Return a single JSON object matching the provided schema. No markdown fence, no \
commentary outside the JSON."""


#: Human-readable language names, so the prompt reads naturally rather than
#: telling the model to write in "ar".
LANGUAGE_NAMES = {
    "en": "English",
    "ar": "Arabic",
}


#: Reverse of LANGUAGE_NAMES. Models sometimes answer the schema's "ISO 639-1
#: code" field with the language's English name instead, so the code normalises
#: rather than storing "English" in a field documented as holding "en".
_NAMES_TO_CODES = {name.lower(): code for code, name in LANGUAGE_NAMES.items()}


def normalise_language(value: str) -> str:
    """``English`` -> ``en``; ``ar-EG`` -> ``ar``; anything else unchanged."""
    cleaned = (value or "").strip()
    if not cleaned:
        return ""
    lowered = cleaned.lower()
    if lowered in _NAMES_TO_CODES:
        return _NAMES_TO_CODES[lowered]
    base = lowered.split("-")[0]
    return base if base in LANGUAGE_NAMES else cleaned


def language_name(code: str) -> str:
    """``ar`` -> ``Arabic``. Falls back to the code itself for anything else."""
    return LANGUAGE_NAMES.get((code or "").split("-")[0].lower(), code)


def build_system_prompt(target_language: str) -> str:
    """The system prompt, with the output language substituted in."""
    name = language_name(target_language)
    return SYSTEM_PROMPT.format(language_name=name)


def render_transcript(segments: list[Segment], max_chars: int | None = None) -> str:
    """Render segments as ``[m:ss] text`` lines for the model to cite from.

    The timestamp prefix is the mechanism the whole prompt depends on: the model
    can only cite timestamps it can see, and it sees them in exactly the format
    we ask it to copy.

    ``max_chars`` truncates from the end when set. Every candidate model has at
    least a 128K context window and a 90 minute Arabic video is roughly 25K
    tokens, so this is a guard against pathological input rather than a routine
    chunking step -- the caller is told when it fires.
    """
    lines: list[str] = []
    used = 0
    for segment in segments:
        text = segment.text.strip()
        if not text:
            continue
        line = f"[{segment.timestamp}] {text}"
        if max_chars is not None and used + len(line) > max_chars:
            lines.append("[transcript truncated]")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def build_user_message(
    segments: list[Segment],
    *,
    title: str | None = None,
    duration_s: float | None = None,
    source_language: str | None = None,
    max_chars: int | None = None,
) -> str:
    """The user turn: light metadata, then the timestamped transcript.

    Metadata is labelled as unverified context rather than fact -- a YouTube
    title is written to attract clicks and regularly misdescribes the video, so
    the model is told it may not summarise from it.
    """
    header = ["<video_metadata>"]
    if title:
        header.append(f"Title as published (may be clickbait; do not summarise from it): {title}")
    if duration_s:
        header.append(f"Duration: {int(duration_s // 60)} min")
    if source_language:
        header.append(f"Transcript language: {language_name(source_language)}")
    header.append("</video_metadata>")

    return (
        "\n".join(header)
        + "\n\n<transcript>\n"
        + render_transcript(segments, max_chars=max_chars)
        + "\n</transcript>"
    )
