#!/usr/bin/env bash
set -euo pipefail

# =============================================================================
# fetch_activity.sh
# Thin wrapper: fetches raw GitHub data via gh CLI, then hands off to Python
# for normalization, enrichment, and aggregation.
# =============================================================================

SCRIPT_DIR="$(dirname "$(realpath "$0")")"

for cmd in gh jq python3; do
  if ! command -v "$cmd" &>/dev/null; then
    echo "ERROR: $cmd is required but not installed."
    exit 1
  fi
done

# Detect username
USERNAME=$(jq -r '.github_username // empty' "$SCRIPT_DIR/config.json")
if [ -z "$USERNAME" ]; then
  USERNAME=$(gh api user --jq '.login')
  echo "Auto-detected GitHub username: $USERNAME"
fi

CONFIG="$SCRIPT_DIR/config.json"
BEFORE_START=$(jq -r '.before_start' "$CONFIG")
BEFORE_END=$(jq -r '.before_end' "$CONFIG")
AFTER_START=$(jq -r '.after_start' "$CONFIG")
AFTER_END=$(jq -r '.after_end' "$CONFIG")
OUTPUT_DIR="$SCRIPT_DIR/$(jq -r '.output_dir' "$CONFIG")"
mkdir -p "$OUTPUT_DIR"

RAW_DIR="$OUTPUT_DIR/raw"
mkdir -p "$RAW_DIR"

echo "============================================"
echo " GitHub Activity Fetcher"
echo "============================================"
echo " Username:      $USERNAME"
echo " Before:        $BEFORE_START .. $BEFORE_END"
echo " After:         $AFTER_START .. $AFTER_END"
echo "============================================"
echo ""

# ---------------------------------------------------------------------------
# 1. COMMITS via search API (uses author-date, not push date)
# ---------------------------------------------------------------------------
fetch_commits() {
  local start="$1" end="$2" page=1
  local outfile="$RAW_DIR/commits.json"
  echo -n "" > "$outfile.tmp"

  while true; do
    local q="author:${USERNAME}+author-date:${start}..${end}"
    local result
    result=$(gh api "search/commits?q=${q}&sort=author-date&order=asc&per_page=100&page=${page}" \
      --header "Accept: application/vnd.github.cloak-preview+json" 2>/dev/null) || break

    local items
    items=$(echo "$result" | jq '.items // []')
    local count
    count=$(echo "$items" | jq 'length')

    if [ "$count" -eq 0 ]; then break; fi
    echo "$items" >> "$outfile.tmp"

    if [ "$count" -lt 100 ]; then break; fi
    page=$((page + 1))
    sleep 0.5
  done

  # Merge all pages into single array
  if [ -s "$outfile.tmp" ]; then
    jq -s 'add' "$outfile.tmp" > "$outfile"
  else
    echo "[]" > "$outfile"
  fi
  rm -f "$outfile.tmp"
  echo "   $(jq 'length' "$outfile") commits fetched"
}

echo "[1/8] Fetching commits..."
fetch_commits "$BEFORE_START" "$AFTER_END"

# ---------------------------------------------------------------------------
# 2. PULL REQUESTS created by user
# ---------------------------------------------------------------------------
echo "[2/8] Fetching pull requests created..."
fetch_search_issues() {
  local type="$1" qualifier="$2" outfile="$3"
  local page=1
  echo -n "" > "$outfile.tmp"

  while true; do
    local q="author:${USERNAME}+created:${BEFORE_START}..${AFTER_END}"
    if [ "$type" = "pr" ]; then
      q="${q}+is:pr"
    elif [ "$type" = "issue" ]; then
      q="${q}+is:issue"
    fi
    if [ -n "$qualifier" ]; then
      q="${q}+${qualifier}"
    fi
    local result
    result=$(gh api "search/issues?q=${q}&sort=created&order=asc&per_page=100&page=${page}" 2>/dev/null) || break

    local items
    items=$(echo "$result" | jq '.items // []')
    local count
    count=$(echo "$items" | jq 'length')

    if [ "$count" -eq 0 ]; then break; fi
    echo "$items" >> "$outfile.tmp"

    if [ "$count" -lt 100 ]; then break; fi
    page=$((page + 1))
    sleep 0.5
  done

  if [ -s "$outfile.tmp" ]; then
    jq -s 'add' "$outfile.tmp" > "$outfile"
  else
    echo "[]" > "$outfile"
  fi
  rm -f "$outfile.tmp"
  echo "   $(jq 'length' "$outfile") items fetched"
}

fetch_search_issues "pr" "" "$RAW_DIR/prs_created.json"

# ---------------------------------------------------------------------------
# 3. ISSUES created by user
# ---------------------------------------------------------------------------
echo "[3/8] Fetching issues created..."
fetch_search_issues "issue" "" "$RAW_DIR/issues_created.json"

# ---------------------------------------------------------------------------
# 4. PR REVIEWS, PR REVIEW COMMENTS, ISSUE COMMENTS, COMMIT COMMENTS
#    Use the Events API for the user (covers many event types)
# ---------------------------------------------------------------------------
echo "[4/8] Fetching user events (reviews, comments, etc.)..."
fetch_user_events() {
  local outfile="$RAW_DIR/events.json"
  local page=1
  echo -n "" > "$outfile.tmp"

  # Events API only returns last 90 days / 300 events per type
  # We'll also use other endpoints below to fill gaps
  while true; do
    local result
    result=$(gh api "users/${USERNAME}/events?per_page=100&page=${page}" 2>/dev/null) || break

    local count
    count=$(echo "$result" | jq 'length')
    if [ "$count" -eq 0 ]; then break; fi
    echo "$result" >> "$outfile.tmp"

    if [ "$count" -lt 100 ] || [ "$page" -ge 10 ]; then break; fi
    page=$((page + 1))
    sleep 0.3
  done

  if [ -s "$outfile.tmp" ]; then
    jq -s 'add' "$outfile.tmp" > "$outfile"
  else
    echo "[]" > "$outfile"
  fi
  rm -f "$outfile.tmp"
  echo "   $(jq 'length' "$outfile") events fetched"
}

fetch_user_events

# ---------------------------------------------------------------------------
# 5. PR REVIEWS via GraphQL — query per-year to cover full date range
#    Strategy: search for PRs where user is a reviewer, then fetch
#    individual review records with timestamps via REST API.
#    contributionsCollection only counts reviews on OTHER people's repos,
#    so we use search + per-PR review listing instead.
# ---------------------------------------------------------------------------
echo "[5/8] Fetching PR reviews (search + per-PR review listing)..."
fetch_pr_reviews() {
  local outfile="$RAW_DIR/pr_review_comments.json"
  echo "[]" > "$outfile"

  # Step 1: Find all PRs where user is involved as reviewer
  # We search for PRs reviewed by the user across the full date range
  local page=1
  local pr_urls="[]"

  while true; do
    local q="type:pr+reviewed-by:${USERNAME}+created:${BEFORE_START}..${AFTER_END}"
    local result
    result=$(gh api "search/issues?q=${q}&sort=created&order=asc&per_page=100&page=${page}" 2>/dev/null) || break

    local items
    items=$(echo "$result" | jq '[.items[] | {url: .pull_request.url, number: .number, title: .title, repo_url: .repository_url}] // []')
    local count
    count=$(echo "$items" | jq 'length')

    if [ "$count" -eq 0 ]; then break; fi
    pr_urls=$(echo "$pr_urls" | jq --argjson new "$items" '. + $new')

    if [ "$count" -lt 100 ]; then break; fi
    page=$((page + 1))
    sleep 1
  done

  local pr_count
  pr_count=$(echo "$pr_urls" | jq 'length')
  echo "   Found $pr_count PRs where you submitted reviews"

  # Step 2: For each PR, fetch the actual review records with timestamps
  local tmpdir
  tmpdir=$(mktemp -d)
  local idx=0

  echo "$pr_urls" | jq -c '.[]' | while IFS= read -r pr_info; do
    idx=$((idx + 1))
    echo -ne "\r   Processing PR $idx / $pr_count..."

    local pr_api_url
    pr_api_url=$(echo "$pr_info" | jq -r '.url')
    local pr_number
    pr_number=$(echo "$pr_info" | jq -r '.number')
    local pr_title
    pr_title=$(echo "$pr_info" | jq -r '.title')

    if [ -z "$pr_api_url" ] || [ "$pr_api_url" = "null" ]; then continue; fi

    # Fetch reviews for this PR
    local reviews
    reviews=$(gh api "${pr_api_url}/reviews?per_page=100" 2>/dev/null) || continue

    # Filter to only this user's reviews and format them
    local user_reviews
    user_reviews=$(echo "$reviews" | jq --arg user "$USERNAME" --arg pr_num "$pr_number" --arg pr_title "$pr_title" '
      [.[] | select(.user.login == $user) | {
        occurredAt: .submitted_at,
        pullRequestReview: {
          createdAt: .submitted_at,
          state: .state,
          review_id: .id,
          pullRequest: {
            title: $pr_title,
            number: ($pr_num | tonumber),
            repository: {
              nameWithOwner: (.pull_request_url // "" | split("/repos/")[1] // "" | split("/pulls")[0])
            }
          }
        }
      }]
    ')

    local review_count
    review_count=$(echo "$user_reviews" | jq 'length')
    if [ "$review_count" -gt 0 ]; then
      echo "$user_reviews" > "$tmpdir/review_${idx}.json"
    fi

    sleep 0.3
  done

  echo ""

  # Single merge at the end instead of O(n²) read-merge-write per PR
  if ls "$tmpdir"/review_*.json 1>/dev/null 2>&1; then
    jq -s 'add' "$tmpdir"/review_*.json > "$outfile"
  else
    echo "[]" > "$outfile"
  fi
  rm -rf "$tmpdir"

  echo "   $(jq 'length' "$outfile") total PR review records fetched"
}

fetch_pr_reviews

# ---------------------------------------------------------------------------
# 6. ISSUE COMMENTS via search API
# ---------------------------------------------------------------------------
echo "[6/8] Fetching issue comments via search..."
fetch_issue_comments() {
  local outfile="$RAW_DIR/issue_comments.json"
  local page=1
  echo -n "" > "$outfile.tmp"

  while true; do
    local q="commenter:${USERNAME}+created:${BEFORE_START}..${AFTER_END}"
    local result
    result=$(gh api "search/issues?q=${q}&sort=created&order=asc&per_page=100&page=${page}" 2>/dev/null) || break

    local items
    items=$(echo "$result" | jq '.items // []')
    local count
    count=$(echo "$items" | jq 'length')

    if [ "$count" -eq 0 ]; then break; fi
    echo "$items" >> "$outfile.tmp"

    if [ "$count" -lt 100 ]; then break; fi
    page=$((page + 1))
    sleep 0.5
  done

  if [ -s "$outfile.tmp" ]; then
    jq -s 'add' "$outfile.tmp" > "$outfile"
  else
    echo "[]" > "$outfile"
  fi
  rm -f "$outfile.tmp"
  echo "   $(jq 'length' "$outfile") commented issues fetched"
}

fetch_issue_comments

# ---------------------------------------------------------------------------
# 7. CONTRIBUTION CALENDAR via GraphQL (yearly heatmap data)
# ---------------------------------------------------------------------------
echo "[7/8] Fetching contribution calendars via GraphQL..."
fetch_contribution_years() {
  local outfile="$RAW_DIR/contribution_calendar.json"
  echo "[]" > "$outfile"

  # Fetch for each year in range
  local start_year=$(echo "$BEFORE_START" | cut -d'-' -f1)
  local end_year=$(echo "$AFTER_END" | cut -d'-' -f1)

  for year in $(seq "$start_year" "$end_year"); do
    local from="${year}-01-01T00:00:00Z"
    local to="${year}-12-31T23:59:59Z"

    local query="query {
      user(login: \"$USERNAME\") {
        contributionsCollection(from: \"$from\", to: \"$to\") {
          contributionCalendar {
            totalContributions
            weeks {
              contributionDays {
                date
                contributionCount
                weekday
              }
            }
          }
        }
      }
    }"

    local result
    result=$(gh api graphql -f query="$query" 2>/dev/null) || continue

    local days
    days=$(echo "$result" | jq "[.data.user.contributionsCollection.contributionCalendar.weeks[].contributionDays[]] | map(. + {year: $year})")

    local current
    current=$(cat "$outfile")
    echo "$current" | jq --argjson new "$days" '. + $new' > "$outfile"

    sleep 0.3
  done

  echo "   $(jq 'length' "$outfile") calendar days fetched"
}

fetch_contribution_years

# ---------------------------------------------------------------------------
# 8. MERGED PRs (search for merged PRs by author)
# ---------------------------------------------------------------------------
echo "[8/8] Fetching merged pull requests..."
fetch_merged_prs() {
  local outfile="$RAW_DIR/prs_merged.json"
  local page=1
  echo -n "" > "$outfile.tmp"

  while true; do
    local q="is:pr+is:merged+author:${USERNAME}+merged:${BEFORE_START}..${AFTER_END}"
    local result
    result=$(gh api "search/issues?q=${q}&sort=created&order=asc&per_page=100&page=${page}" 2>/dev/null) || break

    local items
    items=$(echo "$result" | jq '.items // []')
    local count
    count=$(echo "$items" | jq 'length')

    if [ "$count" -eq 0 ]; then break; fi
    echo "$items" >> "$outfile.tmp"

    if [ "$count" -lt 100 ]; then break; fi
    page=$((page + 1))
    sleep 0.5
  done

  if [ -s "$outfile.tmp" ]; then
    jq -s 'add' "$outfile.tmp" > "$outfile"
  else
    echo "[]" > "$outfile"
  fi
  rm -f "$outfile.tmp"
  echo "   $(jq 'length' "$outfile") merged PRs fetched"
}

fetch_merged_prs

echo ""
echo "============================================"
echo " Raw data saved to: $RAW_DIR/"
echo " Now running Python normalization..."
echo "============================================"
echo ""

# Hand off to Python for normalization + aggregation
python3 "$SCRIPT_DIR/process_activity.py" --config "$CONFIG" --raw-dir "$RAW_DIR" --username "$USERNAME"

echo ""
echo "============================================"
echo " Done!"
echo "============================================"
