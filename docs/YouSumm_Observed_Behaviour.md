# YouSumm: Observed Behaviour and Reverse-Engineering Notes

**Product:** "Youtube Transcripts - YouSumm", an iOS app (App Store listing). The website yousumm.com could not be opened during research, and no official FAQ was found. Similarly named tools exist (YouSum, YSumm, YouSummy, youtubesummary.com) and are kept separate here.

**Evidence tags**
- **[Tested]**: observed first-hand in black-box testing
- **[Documented]**: stated on a public page (App Store listing, reviews, other products' docs)
- **[Assumed]**: inference, not confirmed

---

## 1. Product basics
- iOS app where the user pastes a YouTube link. **[Documented]**
- Advertised features: transcription from YouTube URLs, bullet-point summaries, keyword extraction, export as text, SRT or VTT. **[Documented]**
- Lists 10+ languages (English, Spanish, French, German, Japanese and more). Arabic is not named, so Arabic support is unconfirmed. **[Documented]**
- Monetization: free tier, a weekly plan (about $5.99) and a yearly Pro plan (about $50-60). Prices vary by store region. **[Documented]**
- Output has a transcript (with timestamps or as plain text, two views) and an "Intelligence" tab with three formats: summary, key points, Q&A. **[Tested]**

## 2. Video has captions (happy path)
- A 1h27 video with auto-generated captions gave a transcript and intelligence in about 15 seconds. The full transcript finished loading in under a minute. **[Tested]**
- The speed suggests it reads the existing caption track and does no audio processing. **[Assumed]**
- The transcript probably goes to a fast LLM in one pass. Chunking for very long transcripts is possible but unconfirmed. **[Assumed]**

## 3. No captions exist
- Videos with no sound, bird sounds only, and Arabic audio with no captions all returned "YouTube does not provide subtitles for this video." **[Tested]**
- The marketing says it converts speech to text automatically, but the tests show no audio transcription. The marketing wording and the behaviour do not match. **[Documented vs Tested]**
- Other tools fall into two camps. youtubesummary.com works only from subtitles. YT Summarizer uses Whisper as a fallback. This is context from other products, not evidence about YouSumm. **[Documented, other products]**

## 4. Captions not ready yet
- The app shows a message that subtitles aren't available yet, that the user will be notified, and that it can take up to 24 hours. **[Tested]**
- The video stays in the feed in a waiting state. **[Tested]**
- This suggests a background job that re-checks YouTube and sends a push notification. **[Assumed]**

## 5. Non-speech content
- A music-only video produced [Music], [Applause] and random letters as the transcript. There is no filtering. **[Tested]**
- Not yet checked: what the summary said for that video, and whether it invented content.

## 6. Language and translation
- An English video with Arabic output returned "not available." **[Tested]**
- An Arabic video with no English subtitles does not work. **[Tested]**
- The tool may read only English tracks or YouTube-translated tracks. **[Assumed]**
- Open question: does an Arabic video with Arabic captions work, and in which output language?

## 7. Repeat submissions
- Submitting the same link twice created two separate feed entries. **[Tested]**
- No deduplication is visible, so whether a cache exists underneath is unknown. **[Assumed]**

## 8. Inaccessible videos (private, removed, invalid)
- Not tested. For comparison, ScreenApp states that private videos cannot be fetched from a link and need a manual download and upload. **[Documented, other product]**

---

## Summary table

| Scenario | YouSumm behaviour | Evidence | Pipeline response |
|---|---|---|---|
| Captions exist, long video (1h27) | Result in ~15s, full transcript under 1 min | Tested | Fetch caption track, chunk long transcripts, summarize |
| No captions, no sound | "YouTube does not provide subtitles" | Tested | Detect no speech, return a clear error, no summary |
| No captions, birds only | Same message | Tested | Same as above |
| No captions, Arabic speech | Same message | Tested | Transcript API, then speech recognition (Arabic-capable) |
| Captions not ready yet | Waits up to 24h, notifies later | Tested | Run speech recognition now, or return a retry-later status |
| Music-only video | Shows [Music] tags and random letters | Tested | Filter sound tags, refuse to summarize if little real speech remains |
| English video, Arabic output | "Not available" | Tested | Translate the transcript and summary |
| Arabic video, no English subtitles | Does not work | Tested | Translate Arabic to English |
| Same link submitted twice | Two feed entries | Tested | Cache by video ID, return the same result |
| Private, removed, invalid link | Not tested | n/a | Check access first, return a specific error |
| Speech recognition fallback | None observed | Assumed | Own fallback chain is the main advantage |
| Background re-check and notification | Observed behaviour | Assumed | Optional: queue and retry job |

## Still to test (if time allows)
- Arabic video with Arabic captions
- Private, removed or invalid link and its error message
- Summary shown for the music-only video

## Sources
- App Store listing: https://apps.apple.com/us/app/youtube-transcripts-yousumm/id6478016236
- App Gallery listing: https://appgallery.io/triay0/youtube-transcripts-yousumm
- Elephas review: https://elephas.app/blog/best-youtube-transcription-apps-mac
- youtubesummary.com: https://youtubesummary.com/?ref_type=adv
- YT Summarizer blog: https://ytsummarizer-blog.vercel.app/blog/youtube-summarizer-not-working-common-problems-fixes
- ScreenApp: https://screenapp.io/features/youtube-video-summarizer