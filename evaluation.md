# Evaluation against the brief — open gaps

Working list, audited against `docs/assigment.md`. Items are deleted as they are
resolved. Last updated 23 December 2026, 23:00.

**Resolved so far**

- Task 2 architecture document — `docs/ARCHITECTURE.md` (+ PDF, 4 pages).
- Test results deliverable — `output/comparison.md` regenerated.
- The six-video test matrix — now complete, see below.
- The harness now runs the summary stage, so the results carry real cost,
  key-point counts and citation-verification rates. All three successful
  samples verified **100%** of their citations.
- Cached runs no longer report 0.00s/$0: measurements carry forward from the
  last cold run and the row is marked `*`.
- Superseded runs are archived to `output/ours/archive/` and listed in
  `comparison.md`, so a tier that fires once still leaves evidence.

**The 22:04 run changed the picture.** Tier 1 was no longer bot-gated, and
**tier 3 produced a transcript end to end for the first time**: the
"without subtitles" sample ran captions → yt-dlp → Supadata (206 Transcript
Unavailable) → `local:faster-whisper`, 49 English segments in 77s, $0. Every
brief dimension is now covered by a real run — Arabic, English, with captions,
without captions, >60 min — and the mandatory "fallback mechanisms that switch
automatically" is demonstrated across all four tiers on one video.

---

## 1. README is stale in three places, one of them now wrong

- `README.md:7-8` still says the architecture document is outstanding.
- `README.md:255` defers to it as "(hours 8-9)" instead of linking.
- **`README.md:343-346` claims tier 3 "has never produced a transcript end to
  end". That is now false.** So is the test-matrix claim at `README.md:347-349`
  ("2 of 7 verified"). The headline example at `README.md:72-87` shows a
  Supadata run with tier 1 blocked, which was true when written but no longer
  matches `comparison.md`.

Understating what works is a real cost under "functionality and reliability of
fallback mechanisms".

## 2. `make compare` is documented but does not exist

`output/README.md` tells the reader to "Re-run with `make compare`", and
`config.py:248` refers to the same command, but the Makefile has no `compare`
target. Worse, `output/README.md` is *generated* by
`scripts/compare_yousumm_samples.py:372`, so every run rewrites the wrong
instruction. Fix is a Makefile target, or correcting the generated text to:

```bash
uv run python scripts/compare_yousumm_samples.py
```

## 3. "Actual time spent" is not recorded

An explicit deliverable, flagged in `docs/plan.md:15`, not yet written.

## 4. The architecture document should carry the captions-timing finding

`-nDBEFGPwgo` had **no caption track at 22:08** — speech recognition was the
only tier that could transcribe it — and **auto-generated captions by 22:46**,
served by tier 1 in 3.6s. That is the "captions not ready yet" case observed
live, on a sample from the brief, and it is first-hand support for the
deferred-retry queue argued for in §1, §5 and §8. The document currently cites
only YouSumm's behaviour for it. Both runs are preserved
(`output/ours/archive/`), so the claim is evidenced.

---

## Watch: tier 2 has no surviving successful run

The run that showed tier 1 blocked and Supadata succeeding was overwritten
before archiving existed. Tier 2 now appears in `comparison.md` only as a
*failure* (206 Transcript Unavailable), and the README's blocked-tier-1 example
is the only evidence it ever carried a run. Archiving prevents a repeat, but it
cannot recover what is already gone — a deliberate tier-2 run (disable tiers 1
and 1b for one sample) would close this.
