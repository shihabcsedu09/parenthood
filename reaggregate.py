#!/usr/bin/env python3
"""
reaggregate.py
Re-reads the granular JSON and re-applies enrichment + aggregation
using the current config.json. No GitHub API calls needed.

Usage:
  python3 reaggregate.py [--config config.json]

This lets you change office hours, time buckets, timezone, fatherhood
date, etc. and instantly get updated aggregated output.
"""

import argparse
import json
import os
from zoneinfo import ZoneInfo

from process_activity import (
    parse_utc,
    enrich_timestamp,
    in_range,
    deduplicate,
    aggregate,
    load_config,
    print_summary,
)


def re_enrich(records, tz, config):
    """Re-apply all timestamp enrichment fields using current config."""
    enriched = []
    for r in records:
        utc_dt = parse_utc(r.get("timestamp_utc"))
        if not utc_dt:
            continue
        new_fields = enrich_timestamp(utc_dt, tz, config)
        if not in_range(new_fields["local_date"], config):
            continue
        # Preserve original metadata, overwrite time-derived fields
        updated = {**r, **new_fields}
        enriched.append(updated)
    return enriched


def main():
    parser = argparse.ArgumentParser(description="Re-aggregate from granular JSON")
    parser.add_argument("--config", default="config.json", help="Path to config.json")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    config_path = args.config if os.path.isabs(args.config) else os.path.join(script_dir, args.config)
    config = load_config(config_path)
    tz = ZoneInfo(config["timezone"])

    output_dir = os.path.join(script_dir, config["output_dir"])
    granular_path = os.path.join(output_dir, config["granular_file"])

    if not os.path.exists(granular_path):
        print(f"ERROR: Granular file not found at {granular_path}")
        print("Run fetch_activity.sh first to collect data.")
        return

    with open(granular_path) as f:
        records = json.load(f)

    print(f"Loaded {len(records)} records from {granular_path}")
    print(f"Re-enriching with timezone={config['timezone']}, "
          f"office_hours={config['office_hours']}")

    records = re_enrich(records, tz, config)
    records = deduplicate(records)
    records.sort(key=lambda r: r.get("timestamp_utc", ""))

    print(f"After re-enrichment: {len(records)} records")

    # Overwrite granular with updated enrichment
    with open(granular_path, "w") as f:
        json.dump(records, f, indent=2, default=str)
    print(f"Updated granular JSON: {granular_path}")

    # Re-aggregate
    agg = aggregate(records, config)
    agg_path = os.path.join(output_dir, config["aggregated_file"])
    with open(agg_path, "w") as f:
        json.dump(agg, f, indent=2, default=str)
    print(f"Updated aggregated JSON: {agg_path}")

    print_summary(agg, config)


if __name__ == "__main__":
    main()
