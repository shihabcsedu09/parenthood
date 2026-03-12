#!/usr/bin/env python3
"""
process_activity.py
Reads raw GitHub API JSON files, normalizes into granular records,
then derives aggregated statistics. Produces two JSON outputs and
a console summary.
"""

import argparse
import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from statistics import mean, median
from zoneinfo import ZoneInfo


# =============================================================================
# CONFIG
# =============================================================================

def load_config(config_path):
    with open(config_path) as f:
        return json.load(f)


# =============================================================================
# TIMESTAMP HELPERS
# =============================================================================

def parse_utc(ts_str):
    """Parse an ISO timestamp string into a timezone-aware UTC datetime."""
    if not ts_str or ts_str == "null":
        return None
    ts_str = ts_str.replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(ts_str).astimezone(timezone.utc)
    except (ValueError, TypeError):
        return None


def enrich_timestamp(utc_dt, tz, config):
    """Convert UTC datetime to local and produce all enrichment fields."""
    local_dt = utc_dt.astimezone(tz)
    local_date = local_dt.strftime("%Y-%m-%d")
    local_hour = local_dt.hour
    weekday = local_dt.strftime("%A")
    is_weekend = local_dt.weekday() >= 5

    office_start = config["office_hours"]["start"]
    office_end = config["office_hours"]["end"]
    is_office = (not is_weekend) and (office_start <= local_hour < office_end)

    fatherhood = config["fatherhood_date"]
    period = "before_fatherhood" if local_date < fatherhood else "after_fatherhood"

    bucket_label = "unknown"
    for b in config["time_buckets"]:
        if b["start"] <= local_hour < b["end"]:
            bucket_label = b["label"]
            break

    return {
        "timestamp_utc": utc_dt.isoformat(),
        "timestamp_local": local_dt.isoformat(),
        "local_date": local_date,
        "local_time": local_dt.strftime("%H:%M:%S"),
        "local_hour": local_hour,
        "weekday": weekday,
        "is_weekend": is_weekend,
        "is_office_hour": is_office,
        "period_label": period,
        "time_bucket": bucket_label,
        "month": local_dt.strftime("%Y-%m"),
    }


def in_range(local_date, config):
    """Check if a date falls within either the before or after window."""
    return config["before_start"] <= local_date <= config["after_end"]


# =============================================================================
# NORMALIZERS — one per raw data source
# =============================================================================

def normalize_commits(raw_dir, tz, config):
    path = os.path.join(raw_dir, "commits.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        items = json.load(f)

    records = []
    for item in items:
        authored = item.get("commit", {}).get("author", {}).get("date")
        committed = item.get("commit", {}).get("committer", {}).get("date")
        utc_dt = parse_utc(authored) or parse_utc(committed)
        if not utc_dt:
            continue

        repo_full = item.get("repository", {}).get("full_name", "unknown/unknown")
        parts = repo_full.split("/", 1)
        enriched = enrich_timestamp(utc_dt, tz, config)
        if not in_range(enriched["local_date"], config):
            continue

        msg = (item.get("commit", {}).get("message") or "").split("\n")[0]
        record = {
            "activity_type": "commit",
            "source_type": "commit",
            "repo_name": parts[1] if len(parts) > 1 else parts[0],
            "repo_owner": parts[0],
            "commit_sha": item.get("sha", ""),
            "authored_date": authored,
            "committed_date": committed,
            "message": msg,
            **enriched,
        }
        records.append(record)
    return records


def normalize_prs_created(raw_dir, tz, config):
    path = os.path.join(raw_dir, "prs_created.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        items = json.load(f)

    records = []
    for item in items:
        utc_dt = parse_utc(item.get("created_at"))
        if not utc_dt:
            continue
        enriched = enrich_timestamp(utc_dt, tz, config)
        if not in_range(enriched["local_date"], config):
            continue

        repo_url = item.get("repository_url", "")
        repo_full = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else "unknown/unknown"
        parts = repo_full.split("/", 1)

        record = {
            "activity_type": "pr_created",
            "source_type": "pull_request",
            "repo_name": parts[1] if len(parts) > 1 else parts[0],
            "repo_owner": parts[0],
            "pr_number": item.get("number"),
            "pr_title": item.get("title", ""),
            **enriched,
        }
        records.append(record)
    return records


def normalize_issues_created(raw_dir, tz, config):
    path = os.path.join(raw_dir, "issues_created.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        items = json.load(f)

    records = []
    for item in items:
        # Skip pull requests that appear in issue search
        if item.get("pull_request"):
            continue
        utc_dt = parse_utc(item.get("created_at"))
        if not utc_dt:
            continue
        enriched = enrich_timestamp(utc_dt, tz, config)
        if not in_range(enriched["local_date"], config):
            continue

        repo_url = item.get("repository_url", "")
        repo_full = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else "unknown/unknown"
        parts = repo_full.split("/", 1)

        record = {
            "activity_type": "issue_created",
            "source_type": "issue",
            "repo_name": parts[1] if len(parts) > 1 else parts[0],
            "repo_owner": parts[0],
            "issue_number": item.get("number"),
            "issue_title": item.get("title", ""),
            **enriched,
        }
        records.append(record)
    return records


def normalize_prs_merged(raw_dir, tz, config):
    path = os.path.join(raw_dir, "prs_merged.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        items = json.load(f)

    records = []
    for item in items:
        # Use closed_at as proxy for merge time
        utc_dt = parse_utc(item.get("closed_at") or item.get("created_at"))
        if not utc_dt:
            continue
        enriched = enrich_timestamp(utc_dt, tz, config)
        if not in_range(enriched["local_date"], config):
            continue

        repo_url = item.get("repository_url", "")
        repo_full = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else "unknown/unknown"
        parts = repo_full.split("/", 1)

        record = {
            "activity_type": "pr_merged",
            "source_type": "pull_request_merged",
            "repo_name": parts[1] if len(parts) > 1 else parts[0],
            "repo_owner": parts[0],
            "pr_number": item.get("number"),
            "pr_title": item.get("title", ""),
            **enriched,
        }
        records.append(record)
    return records


def normalize_pr_review_comments(raw_dir, tz, config):
    path = os.path.join(raw_dir, "pr_review_comments.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        items = json.load(f)

    records = []
    for item in items:
        utc_dt = parse_utc(item.get("occurredAt"))
        if not utc_dt:
            review = item.get("pullRequestReview", {})
            utc_dt = parse_utc(review.get("createdAt"))
        if not utc_dt:
            continue
        enriched = enrich_timestamp(utc_dt, tz, config)
        if not in_range(enriched["local_date"], config):
            continue

        review = item.get("pullRequestReview", {})
        pr = review.get("pullRequest", {})
        repo_full = pr.get("repository", {}).get("nameWithOwner", "unknown/unknown")
        parts = repo_full.split("/", 1)

        record = {
            "activity_type": "pr_review",
            "source_type": "pull_request_review",
            "repo_name": parts[1] if len(parts) > 1 else parts[0],
            "repo_owner": parts[0],
            "review_state": review.get("state", ""),
            "pr_number": pr.get("number"),
            "pr_title": pr.get("title", ""),
            **enriched,
        }
        records.append(record)
    return records


def normalize_issue_comments(raw_dir, tz, config):
    """Issue comments fetched via search (issues where user commented)."""
    path = os.path.join(raw_dir, "issue_comments.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        items = json.load(f)

    records = []
    for item in items:
        utc_dt = parse_utc(item.get("updated_at") or item.get("created_at"))
        if not utc_dt:
            continue
        enriched = enrich_timestamp(utc_dt, tz, config)
        if not in_range(enriched["local_date"], config):
            continue

        repo_url = item.get("repository_url", "")
        repo_full = "/".join(repo_url.rstrip("/").split("/")[-2:]) if repo_url else "unknown/unknown"
        parts = repo_full.split("/", 1)

        is_pr = bool(item.get("pull_request"))
        record = {
            "activity_type": "pr_review_comment" if is_pr else "issue_comment",
            "source_type": "pull_request_review_comment" if is_pr else "issue_comment",
            "repo_name": parts[1] if len(parts) > 1 else parts[0],
            "repo_owner": parts[0],
            "issue_number": item.get("number"),
            "issue_title": item.get("title", ""),
            **enriched,
        }
        records.append(record)
    return records


def normalize_events(raw_dir, tz, config):
    """Normalize the user events API data for event types not covered above."""
    path = os.path.join(raw_dir, "events.json")
    if not os.path.exists(path):
        return []
    with open(path) as f:
        items = json.load(f)

    type_map = {
        "CommitCommentEvent": ("commit_comment", "commit_comment"),
        "IssueCommentEvent": ("issue_comment", "issue_comment"),
        "PullRequestReviewEvent": ("pr_review", "pull_request_review"),
        "PullRequestReviewCommentEvent": ("pr_review_comment", "pull_request_review_comment"),
    }

    records = []
    for item in items:
        etype = item.get("type", "")
        if etype not in type_map:
            continue

        activity_type, source_type = type_map[etype]
        utc_dt = parse_utc(item.get("created_at"))
        if not utc_dt:
            continue
        enriched = enrich_timestamp(utc_dt, tz, config)
        if not in_range(enriched["local_date"], config):
            continue

        repo_full = item.get("repo", {}).get("name", "unknown/unknown")
        parts = repo_full.split("/", 1)

        record = {
            "activity_type": activity_type,
            "source_type": source_type,
            "repo_name": parts[1] if len(parts) > 1 else parts[0],
            "repo_owner": parts[0],
            **enriched,
        }
        records.append(record)
    return records


# =============================================================================
# DEDUPLICATION
# =============================================================================

def deduplicate(records):
    """Remove duplicate records based on (activity_type, timestamp_utc, repo_name)."""
    seen = set()
    unique = []
    for r in records:
        key = (r["activity_type"], r["timestamp_utc"], r.get("repo_name", ""),
               r.get("commit_sha", ""), r.get("pr_number", ""), r.get("issue_number", ""))
        if key not in seen:
            seen.add(key)
            unique.append(r)
    return unique


# =============================================================================
# AGGREGATION ENGINE
# =============================================================================

def aggregate(records, config):
    """Build comprehensive aggregated statistics from granular records."""
    agg = {
        "total_records": len(records),
        "by_period": {},
        "by_activity_type": {},
        "by_hour": {},
        "by_weekday": {},
        "by_time_bucket": {},
        "by_weekend_vs_weekday": {},
        "by_office_hours": {},
        "by_month": {},
        "by_repo": {},
        "before_vs_after": {},
        "bonus_metrics": {},
    }

    periods = ["before_fatherhood", "after_fatherhood"]
    weekdays_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]
    bucket_labels = [b["label"] for b in config["time_buckets"]]

    # Initialize nested structures
    for period in periods:
        agg["by_period"][period] = {
            "total": 0,
            "by_activity_type": Counter(),
            "by_hour": Counter(),
            "by_weekday": Counter(),
            "by_time_bucket": Counter(),
            "weekend": 0,
            "weekday": 0,
            "office_hour": 0,
            "non_office_hour": 0,
            "by_month": Counter(),
            "by_repo": Counter(),
            "active_dates": set(),
            "hours_per_date": defaultdict(set),
        }

    for r in records:
        p = r["period_label"]
        if p not in agg["by_period"]:
            continue
        bp = agg["by_period"][p]
        bp["total"] += 1
        bp["by_activity_type"][r["activity_type"]] += 1
        bp["by_hour"][r["local_hour"]] += 1
        bp["by_weekday"][r["weekday"]] += 1
        bp["by_time_bucket"][r.get("time_bucket", "unknown")] += 1
        if r["is_weekend"]:
            bp["weekend"] += 1
        else:
            bp["weekday"] += 1
        if r["is_office_hour"]:
            bp["office_hour"] += 1
        else:
            bp["non_office_hour"] += 1
        bp["by_month"][r["month"]] += 1
        bp["by_repo"][r["repo_name"]] += 1
        bp["active_dates"].add(r["local_date"])
        bp["hours_per_date"][r["local_date"]].add(r["local_hour"])

    # Compute percentage shares and comparisons
    before = agg["by_period"].get("before_fatherhood", {})
    after = agg["by_period"].get("after_fatherhood", {})
    bt = before.get("total", 0) or 1
    at_ = after.get("total", 0) or 1

    def pct_change(old, new):
        if old == 0:
            return None
        return round(((new - old) / old) * 100, 1)

    def pct_share(count, total):
        if total == 0:
            return 0
        return round((count / total) * 100, 1)

    # --- Time bucket comparison ---
    bucket_comparison = {}
    for label in bucket_labels:
        b_count = before.get("by_time_bucket", {}).get(label, 0)
        a_count = after.get("by_time_bucket", {}).get(label, 0)
        bucket_comparison[label] = {
            "before_count": b_count,
            "after_count": a_count,
            "before_pct": pct_share(b_count, bt),
            "after_pct": pct_share(a_count, at_),
            "pct_change": pct_change(b_count, a_count),
            "share_point_change": round(pct_share(a_count, at_) - pct_share(b_count, bt), 1),
        }
    agg["before_vs_after"]["time_buckets"] = bucket_comparison

    # --- Hour comparison ---
    hour_comparison = {}
    for h in range(24):
        b_count = before.get("by_hour", {}).get(h, 0)
        a_count = after.get("by_hour", {}).get(h, 0)
        hour_comparison[str(h)] = {
            "before_count": b_count,
            "after_count": a_count,
            "before_pct": pct_share(b_count, bt),
            "after_pct": pct_share(a_count, at_),
            "pct_change": pct_change(b_count, a_count),
        }
    agg["before_vs_after"]["hours"] = hour_comparison

    # --- Weekday comparison ---
    weekday_comparison = {}
    for wd in weekdays_order:
        b_count = before.get("by_weekday", {}).get(wd, 0)
        a_count = after.get("by_weekday", {}).get(wd, 0)
        weekday_comparison[wd] = {
            "before_count": b_count,
            "after_count": a_count,
            "before_pct": pct_share(b_count, bt),
            "after_pct": pct_share(a_count, at_),
            "pct_change": pct_change(b_count, a_count),
        }
    agg["before_vs_after"]["weekdays"] = weekday_comparison

    # --- Weekend vs weekday comparison ---
    agg["before_vs_after"]["weekend_vs_weekday"] = {
        "before_weekend_pct": pct_share(before.get("weekend", 0), bt),
        "after_weekend_pct": pct_share(after.get("weekend", 0), at_),
        "before_weekday_pct": pct_share(before.get("weekday", 0), bt),
        "after_weekday_pct": pct_share(after.get("weekday", 0), at_),
        "weekend_share_change": round(
            pct_share(after.get("weekend", 0), at_) - pct_share(before.get("weekend", 0), bt), 1
        ),
    }

    # --- Office hours comparison ---
    agg["before_vs_after"]["office_hours"] = {
        "before_office_pct": pct_share(before.get("office_hour", 0), bt),
        "after_office_pct": pct_share(after.get("office_hour", 0), at_),
        "before_non_office_pct": pct_share(before.get("non_office_hour", 0), bt),
        "after_non_office_pct": pct_share(after.get("non_office_hour", 0), at_),
        "office_share_change": round(
            pct_share(after.get("office_hour", 0), at_) - pct_share(before.get("office_hour", 0), bt), 1
        ),
    }

    # --- Activity type comparison ---
    all_types = set(list(before.get("by_activity_type", {}).keys()) +
                    list(after.get("by_activity_type", {}).keys()))
    type_comparison = {}
    for t in sorted(all_types):
        b_count = before.get("by_activity_type", {}).get(t, 0)
        a_count = after.get("by_activity_type", {}).get(t, 0)
        type_comparison[t] = {
            "before_count": b_count,
            "after_count": a_count,
            "pct_change": pct_change(b_count, a_count),
        }
    agg["before_vs_after"]["activity_types"] = type_comparison

    # --- Monthly trend ---
    monthly = {}
    all_months = sorted(set(
        list(before.get("by_month", {}).keys()) +
        list(after.get("by_month", {}).keys())
    ))
    for m in all_months:
        b_count = before.get("by_month", {}).get(m, 0)
        a_count = after.get("by_month", {}).get(m, 0)
        monthly[m] = {
            "count": b_count + a_count,
            "period": "before_fatherhood" if m < config["fatherhood_date"][:7] else "after_fatherhood",
        }
    agg["before_vs_after"]["monthly_trend"] = monthly

    # --- Per-repo after-hours breakdown ---
    repo_after_hours = Counter()
    repo_total = Counter()
    for r in records:
        if r["period_label"] == "after_fatherhood":
            repo_total[r["repo_name"]] += 1
            if not r["is_office_hour"]:
                repo_after_hours[r["repo_name"]] += 1
    agg["before_vs_after"]["top_repos_after_hours"] = {
        repo: {
            "after_hours_count": repo_after_hours[repo],
            "total": repo_total[repo],
            "after_hours_pct": pct_share(repo_after_hours[repo], repo_total[repo]),
        }
        for repo in sorted(repo_total, key=lambda x: repo_after_hours[x], reverse=True)[:20]
    }

    # =================================================================
    # BONUS METRICS
    # =================================================================
    for period in periods:
        bp = agg["by_period"][period]
        dates = bp.get("active_dates", set())
        hours_per_date = bp.get("hours_per_date", {})

        active_hours_per_day = [len(hours_per_date[d]) for d in dates] if dates else [0]
        all_hours_flat = []
        for d in dates:
            all_hours_flat.extend(hours_per_date[d])

        agg["bonus_metrics"][period] = {
            "active_days": len(dates),
            "avg_active_hours_per_day": round(mean(active_hours_per_day), 2) if active_hours_per_day else 0,
            "median_active_hours_per_day": round(median(active_hours_per_day), 1) if active_hours_per_day else 0,
            "median_active_hour": round(median(all_hours_flat), 1) if all_hours_flat else 0,
            "mean_active_hour": round(mean(all_hours_flat), 1) if all_hours_flat else 0,
        }

    # Coding vs review/comment ratio
    coding_types = {"commit", "pr_created", "pr_merged"}
    review_types = {"pr_review", "pr_review_comment", "issue_comment", "commit_comment", "issue_created"}
    for period in periods:
        bp = agg["by_period"][period]
        coding = sum(bp["by_activity_type"].get(t, 0) for t in coding_types)
        reviewing = sum(bp["by_activity_type"].get(t, 0) for t in review_types)
        total = coding + reviewing or 1
        agg["bonus_metrics"][period]["coding_pct"] = pct_share(coding, total)
        agg["bonus_metrics"][period]["review_comment_pct"] = pct_share(reviewing, total)
        agg["bonus_metrics"][period]["weekday_to_weekend_ratio"] = (
            round(bp["weekday"] / bp["weekend"], 2) if bp["weekend"] > 0 else None
        )

    # Clean up non-serializable sets
    for period in periods:
        bp = agg["by_period"][period]
        bp["active_dates"] = sorted(bp.pop("active_dates", set()))
        bp.pop("hours_per_date", None)
        # Convert Counters to dicts
        for key in ["by_activity_type", "by_hour", "by_weekday", "by_time_bucket", "by_month", "by_repo"]:
            if isinstance(bp.get(key), Counter):
                bp[key] = dict(bp[key])

    return agg


# =============================================================================
# CONSOLE SUMMARY
# =============================================================================

def print_summary(agg, config):
    bva = agg["before_vs_after"]
    bp_before = agg["by_period"].get("before_fatherhood", {})
    bp_after = agg["by_period"].get("after_fatherhood", {})
    bonus_b = agg["bonus_metrics"].get("before_fatherhood", {})
    bonus_a = agg["bonus_metrics"].get("after_fatherhood", {})

    print("\n" + "=" * 60)
    print("  FATHERHOOD IMPACT: GITHUB ACTIVITY ANALYSIS")
    print("  Timezone: " + config["timezone"])
    print("=" * 60)

    print(f"\n  Total activities: {agg['total_records']}")
    print(f"  Before fatherhood: {bp_before.get('total', 0)}")
    print(f"  After fatherhood:  {bp_after.get('total', 0)}")

    # Office hours shift
    oh = bva.get("office_hours", {})
    print(f"\n  --- Office Hours (weekdays {config['office_hours']['start']}:00-{config['office_hours']['end']}:00) ---")
    print(f"  Before: {oh.get('before_office_pct', 0)}% during office hours")
    print(f"  After:  {oh.get('after_office_pct', 0)}% during office hours")
    print(f"  Change: {oh.get('office_share_change', 0):+.1f} percentage points")

    # Weekend shift
    ww = bva.get("weekend_vs_weekday", {})
    print(f"\n  --- Weekend vs Weekday ---")
    print(f"  Weekend share before: {ww.get('before_weekend_pct', 0)}%")
    print(f"  Weekend share after:  {ww.get('after_weekend_pct', 0)}%")
    print(f"  Change: {ww.get('weekend_share_change', 0):+.1f} percentage points")

    # Time bucket shifts
    print(f"\n  --- Time Bucket Shifts ---")
    for label, data in bva.get("time_buckets", {}).items():
        change = data.get("pct_change")
        change_str = f"{change:+.1f}%" if change is not None else "N/A"
        share_change = data.get("share_point_change", 0)
        print(f"  {label:12s}  before: {data['before_pct']:5.1f}%  after: {data['after_pct']:5.1f}%  "
              f"(share {share_change:+.1f}pp, volume {change_str})")

    # Weekday shifts
    print(f"\n  --- Day of Week Shifts ---")
    for wd, data in bva.get("weekdays", {}).items():
        change = data.get("pct_change")
        change_str = f"{change:+.1f}%" if change is not None else "N/A"
        print(f"  {wd:12s}  before: {data['before_pct']:5.1f}%  after: {data['after_pct']:5.1f}%  ({change_str})")

    # Activity type shifts
    print(f"\n  --- Activity Type Shifts ---")
    for t, data in bva.get("activity_types", {}).items():
        change = data.get("pct_change")
        change_str = f"{change:+.1f}%" if change is not None else "N/A"
        print(f"  {t:25s}  before: {data['before_count']:5d}  after: {data['after_count']:5d}  ({change_str})")

    # Bonus metrics
    print(f"\n  --- Work Pattern Metrics ---")
    print(f"  Avg active hours/day  before: {bonus_b.get('avg_active_hours_per_day', 0)}  "
          f"after: {bonus_a.get('avg_active_hours_per_day', 0)}")
    print(f"  Median active hour    before: {bonus_b.get('median_active_hour', 0)}  "
          f"after: {bonus_a.get('median_active_hour', 0)}")
    print(f"  Mean active hour      before: {bonus_b.get('mean_active_hour', 0)}  "
          f"after: {bonus_a.get('mean_active_hour', 0)}")
    print(f"  Coding %              before: {bonus_b.get('coding_pct', 0)}%  "
          f"after: {bonus_a.get('coding_pct', 0)}%")
    print(f"  Review/comment %      before: {bonus_b.get('review_comment_pct', 0)}%  "
          f"after: {bonus_a.get('review_comment_pct', 0)}%")
    wr_b = bonus_b.get("weekday_to_weekend_ratio")
    wr_a = bonus_a.get("weekday_to_weekend_ratio")
    print(f"  Weekday:weekend ratio before: {wr_b if wr_b else 'N/A'}  "
          f"after: {wr_a if wr_a else 'N/A'}")

    # Top after-hours repos
    print(f"\n  --- Top Repos by After-Hours Activity (post-fatherhood) ---")
    for repo, data in list(bva.get("top_repos_after_hours", {}).items())[:10]:
        print(f"  {repo:30s}  {data['after_hours_count']:4d}/{data['total']:4d}  "
              f"({data['after_hours_pct']:.1f}% after-hours)")

    print("\n" + "=" * 60)


# =============================================================================
# MAIN
# =============================================================================

def main():
    parser = argparse.ArgumentParser(description="Process GitHub activity data")
    parser.add_argument("--config", required=True, help="Path to config.json")
    parser.add_argument("--raw-dir", required=True, help="Path to raw JSON directory")
    parser.add_argument("--username", required=True, help="GitHub username")
    args = parser.parse_args()

    config = load_config(args.config)
    tz = ZoneInfo(config["timezone"])
    raw_dir = args.raw_dir
    output_dir = os.path.dirname(raw_dir)

    print(f"Processing raw data from {raw_dir}...")
    print(f"Timezone: {config['timezone']}")

    # Normalize all sources
    all_records = []
    normalizers = [
        ("commits", normalize_commits),
        ("PRs created", normalize_prs_created),
        ("issues created", normalize_issues_created),
        ("PRs merged", normalize_prs_merged),
        ("PR reviews (GraphQL)", normalize_pr_review_comments),
        ("issue comments", normalize_issue_comments),
        ("events API", normalize_events),
    ]

    for name, fn in normalizers:
        records = fn(raw_dir, tz, config)
        print(f"  {name}: {len(records)} records")
        all_records.extend(records)

    # Deduplicate
    before_dedup = len(all_records)
    all_records = deduplicate(all_records)
    print(f"\nDeduplicated: {before_dedup} -> {len(all_records)} records")

    # Sort by timestamp
    all_records.sort(key=lambda r: r.get("timestamp_utc", ""))

    # Write granular JSON
    granular_path = os.path.join(output_dir, config["granular_file"])
    with open(granular_path, "w") as f:
        json.dump(all_records, f, indent=2, default=str)
    print(f"\nGranular JSON written: {granular_path} ({len(all_records)} records)")

    # Aggregate
    agg = aggregate(all_records, config)

    # Write aggregated JSON
    agg_path = os.path.join(output_dir, config["aggregated_file"])
    with open(agg_path, "w") as f:
        json.dump(agg, f, indent=2, default=str)
    print(f"Aggregated JSON written: {agg_path}")

    # Console summary
    print_summary(agg, config)


if __name__ == "__main__":
    main()
