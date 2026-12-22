# Changelog

All notable changes to Flashpoint are documented here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Releases before
v1.0.0 were not tagged.

## [1.2.0] - 2026-12-22

Conflict Watch now uses AI to decide how two countries relate in a story,
backed by quoted evidence, an escalation agent for uncertain cases, and an
evaluation that measures how often each approach is right.

### Added
- **AI relationship labels.** Every country pair in a story is labelled by
  Claude Haiku 5.5 as conflict, cooperation, diplomacy, economic, only
  mentioned together, or not actually involved (a false keyword match). Each
  label comes with a confidence score and the exact phrase from the story
  that supports it. Pairs labelled "not involved" are removed from the
  history.
- **Escalation agent.** When the labeller is unsure (confidence below 0.7) or
  its quote can't be found in the story, the pair goes to an agent running
  Claude Sonnet 5.5. The agent can read the full article and look up the
  pair's recent history in Flashpoint's database before deciding. It reviews
  at most 4 pairs a day, most uncertain first.
- **Evidence in every timeline.** Each headline under a relationship timeline
  now shows the quoted evidence, how it was labelled (keyword match, AI
  labelled, or agent reviewed) and the confidence.
- **An evaluation suite** in `evals/`, described below.

### Changed
- Flashpoint now refreshes once a day at 06:30 UTC, just before the 07:00 UTC
  daily digest, instead of every 6 hours. The dashboard, alerts and digest all
  run on that daily refresh.
- Each refresh reads the whole feed of every source for conflict history
  (previously up to 40 stories per source), so a daily refresh doesn't miss
  stories on busy feeds. The AI-analysed set for the dashboard is unchanged.

### How it works

1. **Find candidates (keywords).** Whole-word matching proposes every pair of
   countries or groups named in a story's headline and summary. This step is
   cheap and catches nearly everything, but it can't tell a missile strike
   from a phone call, or Gaza the place from Hamas the group.
2. **Label (Haiku 5.5, structured output).** Stories go to Claude in batches
   of 20. Responses are constrained to a JSON schema, so every answer has a
   relation from a fixed list, a confidence and an evidence quote. The model
   is told to judge the relationship between the two named actors, not the
   mood of the story.
3. **Check the evidence.** The code checks that each quote appears in the
   story text. A quote that doesn't is treated as a low-confidence label.
4. **Escalate (Sonnet 5.5 agent with tools).** Uncertain pairs go to an agent
   with two tools: web fetch, to read the article, and a database lookup of
   the pair's history. It decides on its own whether to use them and returns
   a structured verdict with a quote and a short rationale.
5. **Fail safe.** If there is no API key or a call fails, the keyword label
   stays. Pairs whose countries only appear in text Flashpoint no longer holds
   (older rows stored only a headline) also keep their keyword label rather
   than being judged on incomplete text.

### How we evaluate it

- **Data.** Real stored pairs from Flashpoint's own history, drawn from the
  public timeline API, stratified across the keyword labels (conflict,
  diplomatic, alliance, economic). Only pairs whose countries both appear in
  the headline are used, because those are the pairs production can judge.
  161 pairs were sampled; 76 have reference labels (see Results).
- **Answer key.** Reference labels come from Claude Opus 5.5 at high effort,
  a stronger model than either system under test. It reads the full article
  where the publisher allows it, and never sees the systems' answers.
- **Systems compared.** (a) the old keyword labels, (b) the Haiku 5.5
  labeller alone, (c) the labeller plus the Sonnet 5.5 escalation agent. All
  three see only what production sees.
- **Metrics.** Accuracy across the six labels; precision and recall for
  "conflict", the label that drives Conflict Watch; how many wrongly detected
  pairs each system catches; calibration (whether "90% sure" is right about
  90% of the time); escalation rate; and cost per 1,000 pairs from the API's
  own token counts.

### Results

Measured on 76 real pairs from Flashpoint's history (`evals/results.md`):

| System | Accuracy (6 labels) | Conflict precision | Conflict recall | Conflict F1 |
|---|---|---|---|---|
| Keywords (before) | 42% | 50% | 79% | 0.61 |
| Haiku 5.5 labeller | 76% | 71% | 83% | 0.77 |
| Haiku 5.5 + Sonnet 5.5 agent | 86% | 77% | 100% | 0.87 |

- **Keyword "conflict" was a coin flip.** Of the pairs the old method called
  conflict, only half really were. The rest were mostly countries mentioned
  together, or diplomacy.
- **The agent earns its cost on the hard cases.** The labeller sent half the
  pairs to the agent. On those, accuracy went from 27 of 38 to 34 of 38.
- **Confidence is meaningful at the top.** When the labeller said 90% or more,
  it was right 11 times out of 11. Between 70% and 90% it was right 74% of the
  time, and below 70%, 71%. That is why everything under 0.7 escalates.
- **Cost.** The labeller costs about $0.05 per 1,000 pairs. An agent review
  costs about $0.04, mostly for reading the article. In production, with one
  refresh a day and at most 4 reviews, Claude usage for Flashpoint is about
  $0.25 a day in total.

Read these numbers with care:
- 76 pairs is a small sample; each percentage could move by roughly 10 points
  on a larger set.
- The answer key was built for 161 pairs, but the eval was stopped at 76 to
  keep the cost of this release under $3. No prompts were tuned after seeing
  results, so all 76 count as held-out.
- Some disagreements are judgement calls where the answer key is arguable
  (for example, US sanctions on Indian companies labelled economic rather
  than conflict).
- In the eval, every uncertain pair was reviewed. In production the agent is
  capped at 4 reviews a day while roughly half of pairs are uncertain, so live
  accuracy will sit between the labeller-only and agent rows until the cap is
  raised.

### Known limits
- Many publishers block automated article fetching (in testing, NDTV, Al
  Jazeera, The Guardian, France24, Times of India and The Hindu refused,
  while SCMP and Dawn allowed it). When a fetch fails, the agent and the
  answer-key model decide from the headline and summary and say so.
- The answer key is itself a model. It is stronger than the systems it
  grades, but it is not human-verified ground truth.
- The live network graph's edge colours still use keyword types. Only
  Conflict Watch and the timelines use the AI labels for now.

## [1.1.0] - 2026-12-11

### Changed
- Conflict timelines now draw on the whole news feed. Each refresh reads up
  to 40 stories per source (about 350 in total) for conflict history instead
  of only the ~30 that get AI analysis, roughly tripling the data behind each
  timeline. The AI-analysed set and every dashboard metric are unchanged, so
  this adds no AI cost.
- If a story is first recorded from the wider feed and analysed in a later
  refresh, its record is upgraded with the analysis but keeps its original
  date.

### Fixed
- Country detection matched fragments of words, which created relationships
  that weren't in the news: "pla" (for China's army) fired inside words like
  "place" and "plant", and "hamas" fired inside "aane dhamas" in a story about
  elephants in Karnataka. Detection now matches whole words only.
- "Latin American" and "South American" no longer count as the USA. Added
  "U.S.", "White House", "Trump" and "Türkiye" as recognised names.
- Removed the mismatched pairs already recorded in the first week of history
  (a one-off cleanup that runs on deploy).

## [1.0.0] - 2026-12-04

### Added
- **Conflict Watch**: the Actor Network page now keeps history. Every refresh
  stores which actor pairs each story mentions, and a new panel ranks pairs by
  conflict stories this week, with a 14-day sparkline, the trend against the
  week before, and the most severe headline.
- **Relationship timelines**: click a Conflict Watch row, a graph edge, or an
  actor's connection to see a 90-day daily chart of conflict vs other
  coverage for that pair, its peak day, and the headlines behind it.
- API: `GET /api/network/conflicts` and `GET /api/network/timeline`.
