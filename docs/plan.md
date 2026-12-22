Hour one: research and setup. Poke at YouSumm with a few videos, note what you observe, and create the repo, project skeleton, and a config file for keys.

result: see [YouSumm Observed Behaviour](YouSumm_Observed_Behaviour.md)

Hours two to four: the core pipeline. Build the caption fetch first, then the third-party transcript fallback, then the speech recognition fallback with audio chunking so long videos work. Wire them into one automatic chain.

Hour five: summary and translation. Prompt the model to use only the transcript, output a short paragraph plus four to eight timestamped key points, and handle long transcripts by summarizing in chunks.

Hour six: caching and error handling. Cache by video ID, and return clear errors for private, removed, or speechless videos, with no summary generated.

Hour seven: testing. Run at least six videos: Arabic and English, with and without captions, plus one over sixty minutes. Log time, cost, and issues.

Hours eight and nine: the architecture document, covering the fallback chain, providers and pricing, diagram, monthly costs, and risks.

Hour ten: README, cleanup, a check that no keys are committed, and a note on actual time spent and incomplete parts.