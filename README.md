# Parenthood

Analyze how becoming a parent changed your GitHub activity patterns.

Fetches your GitHub contribution data (commits, PRs, reviews, issues, comments) and compares your work patterns before and after a milestone date — time-of-day shifts, weekend vs weekday changes, office-hours impact, and more.

## What it does

1. **Fetches** raw activity data from GitHub's REST, Search, and GraphQL APIs via `gh` CLI
2. **Normalizes** all activity types into a unified format with timezone-aware timestamps
3. **Aggregates** before/after statistics: time buckets, weekday patterns, office hours, repo breakdowns
4. **Prints** a console summary comparing your pre- and post-parenthood work habits

## Prerequisites

- [GitHub CLI (`gh`)](https://cli.github.com/) — authenticated
- `jq`
- Python 3.9+ (uses `zoneinfo`)

## Setup

```bash
cp config.example.json config.json
```

Edit `config.json` with your details:

| Field | Description |
|---|---|
| `github_username` | Your GitHub username (leave empty to auto-detect) |
| `timezone` | Your local timezone (e.g. `America/New_York`) |
| `fatherhood_date` | The milestone date (YYYY-MM-DD) |
| `before_start` / `before_end` | Date range for the "before" period |
| `after_start` / `after_end` | Date range for the "after" period |
| `office_hours` | Start/end hour for what counts as office hours |
| `time_buckets` | Custom time-of-day groupings for analysis |

## Usage

### Full fetch + analysis

```bash
./fetch_activity.sh
```

This fetches all raw data from GitHub, processes it, and outputs:
- `output/granular_activity.json` — every activity record with enriched timestamps
- `output/aggregated_activity.json` — full statistical breakdown
- Console summary with before/after comparisons

### Re-aggregate without re-fetching

If you tweak `config.json` (timezone, office hours, time buckets, date ranges):

```bash
python3 reaggregate.py
```

Re-processes the existing granular data with your updated config. No API calls needed.

## Sample output

```
============================================================
  FATHERHOOD IMPACT: GITHUB ACTIVITY ANALYSIS
============================================================

  Total activities: 4521
  Before fatherhood: 2890
  After fatherhood:  1631

  --- Time Bucket Shifts ---
  12AM-6AM     before:  3.2%  after:  8.1%  (share +4.9pp)
  9AM-12PM     before: 28.4%  after: 22.1%  (share -6.3pp)
  8PM-12AM     before: 12.1%  after: 19.7%  (share +7.6pp)
```

## How it works

The fetch script pulls data from 8 different GitHub API endpoints:

1. Commits (Search API with author-date filtering)
2. PRs created
3. Issues created
4. User events (covers recent reviews/comments)
5. PR reviews (search for reviewed PRs + per-PR review listing)
6. Issue comments
7. Contribution calendar (GraphQL)
8. Merged PRs

The Python processor normalizes everything into a common schema, deduplicates across overlapping sources, enriches with local timezone info, and builds the aggregated comparison.

## License

MIT
