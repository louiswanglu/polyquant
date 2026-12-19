"""Exploratory timing buckets using only the deadline visible at signal time."""

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3

from event_risk import summarize
from fee_audit import audit


def bucket(db, row):
    snapshot = db.execute('''SELECT json_extract(raw,'$.endDate') FROM markets
        WHERE condition=? AND token=? AND observed_ms<=?
        ORDER BY observed_ms DESC LIMIT 1''',
        (row['condition'],row['token'],row['ts_ms'])).fetchone()
    if not snapshot or not isinstance(snapshot[0], str):
        return 'unknown'
    try:
        end = datetime.fromisoformat(snapshot[0].replace('Z','+00:00'))
        if end.tzinfo is None:
            return 'unknown'
        elapsed = end - datetime(1970,1,1,tzinfo=timezone.utc)
    except (ValueError, OverflowError):
        return 'unknown'
    left = (elapsed.days*86400+elapsed.seconds)*1000+elapsed.microseconds//1000-row['ts_ms']
    if left <= 0:
        return 'expired'
    if left <= 60000:
        return '0-60s'
    if left <= 120000:
        return '60-120s'
    return 'over_120s'


def analyze(db, rows):
    groups = defaultdict(list)
    for row in rows:
        groups[bucket(db,row)].append(row)
    return {name:summarize(group,lambda row: audit(db,row)) for name,group in sorted(groups.items())}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('ledgers', type=Path, nargs='+')
    args = parser.parse_args()
    with closing(sqlite3.connect('file:data/markets.sqlite?mode=ro', uri=True)) as markets:
        markets.execute('BEGIN')
        for path in args.ledgers:
            with closing(sqlite3.connect(path.resolve().as_uri()+'?mode=ro', uri=True)) as db:
                rows = (json.loads(r[0]) for r in db.execute('SELECT body FROM paper'))
                print(json.dumps(dict(ledger=str(path), buckets=analyze(markets,rows)), default=str))


if __name__ == '__main__':
    main()
