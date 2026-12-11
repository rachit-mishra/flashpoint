# Changelog

All notable changes to Flashpoint are documented here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Releases before
v1.0.0 were not tagged.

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
