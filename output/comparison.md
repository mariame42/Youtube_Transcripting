# YouSumm vs our pipeline

YouSumm numbers are the hand-recorded app results. Our numbers are from
this run of `scripts/compare_yousumm_samples.py`.

Our time and cost are totals for the whole run -- transcript *and*
summary -- because YouSumm's recorded times cover its summary too.
Citations is the share of summary timestamps that verified against the
transcript; unverifiable ones are removed before the summary is shown.

A `*` marks a row this run served from cache. Its time and cost are the
last cold measurement, carried forward -- a cache hit returns in ~0.0s
for $0, which measures the cache rather than the pipeline.

| Sample | YouSumm processed | YouSumm time | YouSumm language | YouSumm error | Ours processed | Ours time | Ours cost | Ours language | Ours source / error | Summary | Citations |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Arabic as main + more than hour | yes | 4 sec | arabic | - | yes | 45.50s * | $0.00316 | ar | existing_captions via youtube-transcript-api | 8 key points, 6 Q&A | 100% |
| No sound | no | 6 sec | - | No subtitles for this video / youtube doesn't provide su [...] | no | 28.78s * | $0.00000 | - | This video contains no usable speech: only 3 characters of speech remain after filtering n [...] | no transcript to summarise | - |
| Birds sound | no | 40-50 sec first run; later runs instant (cache) | - | No subtitles for this video / youtube doesn't provide su [...] | no | 34.28s * | $0.00000 | - | This video contains no usable speech: only 5 characters of speech remain after filtering n [...] | no transcript to summarise | - |
| Music, subtitles are [music] tags | yes | 4 sec | arabic | - | no | 5.81s * | $0.00000 | - | This video contains no usable speech: only 66 characters of speech remain after filtering [...] | no transcript to summarise | - |
| With subtitles "Hi only" | yes | 4 sec | arabic | - | no | 2.49s * | $0.00000 | - | This video contains no usable speech: only 5 characters of speech remain after filtering n [...] | no transcript to summarise | - |
| With full subtitles | yes | 20 sec | english | - | yes | 12.69s * | $0.00124 | en | existing_captions via youtube-transcript-api | 8 key points, 6 Q&A | 100% |
| Without subtitles | no | 6 sec | - | No subtitles for this video / youtube doesn't provide su [...] | yes | 12.46s * | $0.00104 | en | existing_captions via youtube-transcript-api | 8 key points, 6 Q&A | 100% |

## Superseded runs

The same video can resolve through a different tier on a later run, so
the current table is a snapshot rather than the whole record. Earlier
runs that reached a different verdict or tier are kept in
`output/ours/archive/` and listed here.

| Sample | Run at | Processed | Source / error |
|---|---|---|---|
| Without subtitles | 2026-12-23T22:08:20+04:00 | yes | speech_recognition via local:faster-whisper |

## Per-sample detail

### Arabic as main + more than hour

- URL: https://youtu.be/N6fadxTRTBY
- Requested language: `ar`

**YouSumm**

- time: 4 sec
- processed: yes
- languages: arabic
- error: -

**Ours**

- time: 29.54s transcript + 15.96s summary
- processed: yes
- language: ar
- source: existing_captions via youtube-transcript-api
- cost: $0.00000 transcript + $0.00316 summary = $0.00316
- error: -

Summary:

- provider: openrouter:qwen/qwen4-35b-a3b
- tokens: 34,702 in / 3,005 out
- citations: 21 exact, 0 snapped to a nearby segment, 0 dropped as unverifiable
- coverage note: المقطع عبارة عن حلقة بودكاست كاملة تقريبًا (نحو 87 دقيقة) بين مضيف من إذاعة مختلف و المهندس حسين الخليفة، والنص مأخوذ من تفريغ صوتي فيه أخطاء MANY في التفريغ وتكرار وتداخل بين المتحدثين، لكن مضمونه واضح ومتسلسل.

> حلقة بودكاست مع المهندس حسين الخليفة تروي رحلته من محاولة دخول الطب ثم الانسحاب من مقابلة الكلية التابعة للحرس الوطني بعد أن قال له الطبيب إن يده صغيرة للجراحة، إلى اختيار الهندسة المعمارية بضغط من خاله الذي نبّهه إلى قسوة حياة الطبيب ولاحظ شغفه بالرسم والتشكيل. يشرح تفاصيل اختبار القبول، ومسار الاستديوهات من قصاصات الورق إلى تصميم الفيلا فالمتحف فالبرج، والتضحيات الاجتماعية والصحية التي يفرضها التخصص، وصولًا إلى مشروع تخرجه «جزيرة آمنة» الذي تبنته هيئة السياحة والآثار ولا يزال معلقًا في مكتبة الكلية. ثم يحكي فشلته في الماجستير في أمريكا ومحاولته الثالثة التي قُبل بها في ماجستير التطوير العقاري في جامعة الملك سعود، ومشروعه البحثي عن تعزيز القرى التراثية استثماريًا بقرية ذي عين نموذجًا. يختم برسالة إلى المقبلين على العمارة: المملكة Facing ازدهار في المشاريع التنموية، و«اصنع مستقبلك» بدل انتظار الوظائف المضمونة.

Key points:

- [5:14] انسحب من مقابلة الطب في كلية الطب التابعة للحرس الوطني بعد أن قال له الطبيب إن يده صغيرة للجراحة، ثم رجف يده عند مسك الأدوات في غرفة المحاكاة فاعتذر وخرج محسسًا أن المكان ليس مكانه.
- [7:53] خاله عبد العزيز حوّله عن الطب حين صوّره حياة الطبيب مرتبطة بجهاز البيجر الذي يقطع السفر والزواج والراحة، ثم نبّهه أنه يرسم ويحب التشكيل فاقترحت عليه الهندسة المعمارية.
- [12:51] اختبار القبول في كلية العمارة كان شقًا نظريًا وشقًا للرسم: رسم هندسي باستنساخ زخرفة أو سجادة بالمسطرة، ورسم حر بتكبير صورة صغيرة جدًا إلى حجم A3 بكل تفاصيلها دون مسطرة.
- [18:02] الاستديو هو ما يبني شخصية المعماري: يبدأ بالقصاصات والتكوين والإيقاع والتكرار، ثم فيلا، فمتحف، فتجمع سكني، فبرج، وكلما ارتفع المستوى زادت المشاريع، مع جوري كل أربع أسابيع ولجنة تحكيم في نهاية السمستر.
- ... (4 more)

Transcript preview:

    [0:00] ما صرت اجلس مع اهلي صرت منعزل او احيانا
    [0:03] اقعد في الكليه خلاص يعني كل ما تطورت كل
    [0:06] ما الدراسه اخذتك من الحياه الاجتماعيه ما
    [0:10] عاد في حياه اجتماعيه لما تلتحق بالتخصص
    [0:12] المعماري لازم تكون على يقين تام انك انت
    [0:16] راح تضحي تضحي بحياتك
    [0:20] الاجتماعيه وممكن تضحي شوي تنسى نفسك
    [0:22] وتهمل صحتك فتره الفاينال اللي هو الجوري
    ... (1716 more segments)

Fallback chain:

- youtube_captions: success (1724 segments in ar)

### No sound

- URL: https://youtu.be/q0mmJrkQYaU
- Requested language: `en`

**YouSumm**

- time: 6 sec
- processed: no
- languages: -
- error: No subtitles for this video / youtube doesn't provide subtitles for this video

**Ours**

- time: 28.78s transcript + 0.00s summary
- processed: no
- language: -
- source: -
- cost: $0.00000 transcript + $0.00000 summary = $0.00000
- error: This video contains no usable speech: only 3 characters of speech remain after filtering non-speech audio markers (100% of the transcript). No summary will be generated.

### Birds sound

- URL: https://youtu.be/ocH1NEPn17E
- Requested language: `ar`

**YouSumm**

- time: 40-50 sec first run; later runs instant (cache)
- processed: no
- languages: -
- error: No subtitles for this video / youtube doesn't provide subtitles for this video

**Ours**

- time: 34.28s transcript + 0.00s summary
- processed: no
- language: -
- source: -
- cost: $0.00000 transcript + $0.00000 summary = $0.00000
- error: This video contains no usable speech: only 5 characters of speech remain after filtering non-speech audio markers (100% of the transcript). No summary will be generated.

### Music, subtitles are [music] tags

- URL: https://youtu.be/1F_WfPYqYQk
- Requested language: `ar`

**YouSumm**

- time: 4 sec
- processed: yes
- languages: arabic
- error: -

**Ours**

- time: 5.81s transcript + 0.00s summary
- processed: no
- language: -
- source: -
- cost: $0.00000 transcript + $0.00000 summary = $0.00000
- error: This video contains no usable speech: only 66 characters of speech remain after filtering non-speech audio markers (7% of the transcript). No summary will be generated.

### With subtitles "Hi only"

- URL: https://youtu.be/jscJ8ep7WV4
- Requested language: `ar`

**YouSumm**

- time: 4 sec
- processed: yes
- languages: arabic
- error: -

**Ours**

- time: 2.49s transcript + 0.00s summary
- processed: no
- language: -
- source: -
- cost: $0.00000 transcript + $0.00000 summary = $0.00000
- error: This video contains no usable speech: only 5 characters of speech remain after filtering non-speech audio markers (100% of the transcript). No summary will be generated.

### With full subtitles

- URL: https://youtu.be/X49Hoh5tR-0
- Requested language: `en`

**YouSumm**

- time: 20 sec
- processed: yes
- languages: english
- error: -

**Ours**

- time: 3.07s transcript + 9.62s summary
- processed: yes
- language: en
- source: existing_captions via youtube-transcript-api
- cost: $0.00000 transcript + $0.00124 summary = $0.00124
- error: -

Summary:

- provider: openrouter:qwen/qwen4-35b-a3b
- tokens: 1,953 in / 3,108 out
- citations: 20 exact, 0 snapped to a nearby segment, 0 dropped as unverifiable
- coverage note: The transcript has a gap between 1:11 and 2:51 and appears to cover two separate segments: the Nakhlati app for date farmers, and the HaloCycle brine/salinity project. The figures given (99% of farms, $25,000 per farm, $200 million) are labelled only as 'our regional estimate' and 'our model', with no methodology shown, and the transcript never explains how the voice-note translation works technically.

> Two separate ideas are presented. First, Nakhlati: at Liwa Festival Anna buys dates from Salem, a farmer in Al Dhafra, but the two lose touch when the festival ends because Salem speaks the Emirati dialect on WhatsApp while Anna reads English — so Salem scans a farm token, followers tap once to follow, and his Emirati voice notes become harvest updates in the app that every follower hears in their own language and dialect. Second, a salinity project: along the Al Dhafra coast four desalination plants turn 40% of seawater into freshwater and leave 60% as brine that is dumped back to sea, into ponds or into soil, while around 8,000 inland wells supply farms that a regional estimate says 99% of will be limited by saltier water. HaloCycle proposes routing water by salt content — freshest water to date palms, runoff to Salicornia, saltier water to brine shrimp sold as fish feed, and the saltiest water evaporated to leave harvestable salt — modelled at $25,000 in annual sales per farm and $200 million across 8,000 farms. It ends at a demonstration tank with three pumps and a salinity probe, with the admission that brine is 'a crop we haven't harvested yet'.

Key points:

- [0:01] At Liwa Festival, Anna buys dates from Salem, a farmer in Al Dhafra, but the real problem is that once the festival ends, farmers and visitors lose touch.
- [0:14] Salem speaks the Emirati dialect on WhatsApp while Anna reads English, so Nakhlati is positioned as the thing that connects them all year.
- [0:22] At the festival Anna scans the farm's token, the farm's page opens, and one tap lets her follow the family.
- [0:32] Back on his farm Salem records a voice note in Emirati dialect, which becomes a harvest update in the app carrying the dates, ripeness and timing.
- ... (4 more)

Transcript preview:

    [0:01] At Liwa Festival, Anna buys dates from
    [0:04] Salem, a farmer in Al Dhafra.
    [0:08] This is a real problem in Al Dhafra.
    [0:10] When the festival ends, farmers and
    [0:12] visitors lose touch.
    [0:14] Salem speaks the Emirati dialect on
    [0:16] WhatsApp, and Anna reads English.
    [0:19] Nakhlati connects them all year. At Liwa
    ... (67 more segments)

Fallback chain:

- youtube_captions: success (75 segments in en)

### Without subtitles

- URL: https://youtu.be/-nDBEFGPwgo
- Requested language: `en`

**YouSumm**

- time: 6 sec
- processed: no
- languages: -
- error: No subtitles for this video / youtube doesn't provide subtitles for this video

**Ours**

- time: 3.61s transcript + 8.85s summary
- processed: yes
- language: en
- source: existing_captions via youtube-transcript-api
- cost: $0.00000 transcript + $0.00104 summary = $0.00104
- error: -

Summary:

- provider: openrouter:qwen/qwen4-35b-a3b
- tokens: 1,953 in / 2,568 out
- citations: 26 exact, 0 snapped to a nearby segment, 0 dropped as unverifiable
- coverage note: The transcript covers two unrelated segments and has a silent gap between 1:11 and 2:51 with no content. Some Arabic voice-note lines appear only in the original dialect and are not translated in the transcript except where the narration paraphrases them. No cost, timeline, or deployment details are given for either project.

> The video presents two separate Al Dhafra projects. The first, Nakhlati, is an app that keeps the relationship between date farmers and visitors alive after events like the Liwa Festival: a visitor scans a farm's token, follows the family, and then receives the farmer's WhatsApp voice notes translated into her own language and dialect, turning Salem's Emirati-dialect updates about thinning and Barhi ripeness into an English harvest notice for Anna. The second segment turns to water: at Mirfa 2, reverse osmosis converts only 40% of seawater into freshwater, leaving 60% as brine that goes back to sea, into evaporation ponds, or into soil, damaging marine habitats and limiting crops. HaloCycle proposes routing water by salinity instead — freshest water to date palms, runoff to Salicornia, saltier water to brine shrimp sold as fish feed, and the saltiest left to evaporate into harvestable salt — with a modelled $25,000 in annual sales per farm and $200 million in potential sales across 8,000 farms. It closes on a physical demo tank where a salinity probe and relay controller route water between three tanks, admitting that the brine is still 'a crop we haven't harvested yet.'

Key points:

- [0:08] The stated problem is that when the Liwa Festival ends, farmers and visitors lose touch with each other.
- [0:14] Salem speaks the Emirati dialect on WhatsApp while Anna reads English, and Nakhlati is presented as the thing that connects them all year.
- [0:22] At the festival a visitor scans the farm's token, the farm page opens, and one tap starts the follow.
- [0:54] Salem's voice note becomes a structured harvest update in the app carrying the dates, ripeness and timing — in July, that the Barhi is ripe this week with plenty available.
- ... (4 more)

Transcript preview:

    [0:01] At Liwa Festival, Anna buys dates from
    [0:04] Salem, a farmer in Al Dhafra.
    [0:08] This is a real problem in Al Dhafra.
    [0:10] When the festival ends, farmers and
    [0:12] visitors lose touch.
    [0:14] Salem speaks the Emirati dialect on
    [0:16] WhatsApp, and Anna reads English.
    [0:19] Nakhlati connects them all year. At Liwa
    ... (67 more segments)

Fallback chain:

- youtube_captions: success (75 segments in en)

