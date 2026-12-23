# Evaluation against the brief — open gaps

Audited 23 December 2026 against `docs/assigment.md`. Task 1 (PoC) is
substantially complete: all four output items, 4 auto-switching fallback tiers,
>60 min support, no-fabrication guarantees, caching, provider pricing, no
credentials in the repo. 295 tests pass, `ruff check` clean.

These five gaps remain, in priority order.

## 1. Task 2 (Architecture Document) does not exist

The largest omission. The brief asks for 2–4 pages across 8 named subsections:
YouSumm reverse-engineering, fallback chain rationale, Arabic ASR and compliant
audio acquisition, provider evaluation, architecture diagram, monthly cost at
500 videos/day, risks (YouTube ToS, Arabic quality, hallucination, App Store),
next steps and timeline. `docs/` holds only the observed-behaviour notes, the
plan, and the brief.

Two evaluation criteria — "technical reasoning and architectural decisions" and
"cost awareness" — are judged mostly on this document. Most of the raw material
already exists in `README.md`, `docs/YouSumm_Observed_Behaviour.md` and
`pricing.py`; it needs assembling, not re-researching.

## 2. Test results deliverable is missing from disk

`.gitignore` explicitly whitelists `output/comparison.md` as the deliverable,
and both `README.md:349` and `DEVELOPER.md:117` reference it, but the file is
neither on disk nor in git. Only the raw per-video JSON exists, and that is
gitignored.

## 3. The six-video test matrix is not actually satisfied

Of 7 samples: 2 fully processed (Arabic 106 min + English — covering Arabic,
English, with-captions and >60 min), 2 correctly reached a `no_speech` verdict,
3 ended at `all_sources_failed` with tiers 1/1b bot-gated and tier 3 unable to
download.

So **"videos without captions" has no successful run** — the one dimension tier
3 exists to cover. The README is honest about this, which protects the "identify
limitations" criterion, but it is not evidence under "functionality and
reliability of fallback mechanisms". One residential proxy or a cookies file
would likely unblock tiers 1/1b and finish the three stalled samples.

## 4. The comparison harness never runs the summary stage

`scripts/compare_yousumm_samples.py` imports only `TranscriptPipeline`, so the
saved results carry no summary, no summary cost and no citation-verification
rate. The brief wants cost per run in the test results, and Arabic/English
summary quality is its own evaluation criterion — currently unevidenced outside
the README snippet.

## 5. "Actual time spent" is not recorded

An explicit deliverable, flagged in `docs/plan.md:15`, not yet written.

---

**Order of work:** architecture document (by far the highest marginal return),
then `comparison.md` plus the time-spent note, then extend the harness to cover
the summary stage.

**Worth making prominent in the architecture document** rather than leaving
buried in the README: the recoverable/fatal error taxonomy used as explicit
control flow, and the caching rule that a fact about the *video* is cacheable
but a fact about our *infrastructure* is not.
