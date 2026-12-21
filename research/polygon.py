"""Bounded Polygon taker-event observation; never writes the strategy trade archive."""

import argparse
from contextlib import closing
from decimal import Decimal as D
import json
from pathlib import Path
import re
import sqlite3
import time
from urllib.request import Request, urlopen

RPC = 'https://polygon-bor-rpc.publicnode.com'
EXCHANGE = '0xe3333700ca9d93003f00f0f71f8515005f6c00aa'
MATCH = '0x174b3811690657c217184f89418266767c87e4805d09680c39fc9c031c0cab7c'


def post(payload):
    body = json.dumps(payload).encode()
    req = Request(RPC, data=body, headers={'Content-Type': 'application/json', 'User-Agent': 'polyquant/1.0'})
    with urlopen(req, timeout=15) as response:
        return json.load(response)


def rpc(method, params):
    result = post(dict(jsonrpc='2.0', id=1, method=method, params=params))
    if 'error' in result or result.get('id') != 1 or result.get('result') is None:
        raise ValueError(f'{method}: {result.get("error", "invalid response")}')
    return result['result']


def batch_headers(start, end, send=post):
    requests = [dict(jsonrpc='2.0', id=h, method='eth_getBlockByNumber', params=[hex(h), False])
                for h in range(start, end+1)]
    replies = send(requests)
    if not isinstance(replies, list) or len(replies) != len(requests):
        raise ValueError('incomplete header batch')
    headers = {}
    for reply in replies:
        height = reply.get('id')
        if (type(height) is not int or not start <= height <= end or height in headers
                or 'error' in reply or not isinstance(reply.get('result'), dict)):
            raise ValueError('invalid header response')
        headers[height] = reply['result']
    return headers


def decode(log):
    topics = log['topics']
    if (log['address'].lower() != EXCHANGE or log['removed'] is not False
            or len(topics) != 3 or topics[0].lower() != MATCH
            or not re.fullmatch('0x0{24}[a-fA-F0-9]{40}', topics[2])
            or not re.fullmatch('0x[a-fA-F0-9]{256}', log['data'])
            or not all(re.fullmatch('0x[a-fA-F0-9]{64}', x)
                       for x in (topics[1], log['transactionHash'], log['blockHash']))):
        raise ValueError('unexpected match event')
    side, token, maker, taker = (int(log['data'][i:i+64], 16) for i in range(2, 258, 64))
    if side not in (0, 1) or min(token, maker, taker) <= 0:
        raise ValueError('invalid event values')
    cash, qty = (maker, taker) if side == 0 else (taker, maker)
    if cash > qty:
        raise ValueError('invalid price')
    return (log['transactionHash'].lower(), int(log['logIndex'], 16),
            '0x'+topics[2][-40:].lower(), str(token), ('BUY','SELL')[side],
            str(D(cash)/qty), str(D(qty)/1000000), int(log['blockTimestamp'], 16),
            log['blockHash'].lower(), int(log['blockNumber'], 16))


def capture(db, start, end, fetch=rpc, *, headers=None):
    logs = fetch('eth_getLogs', [dict(address=EXCHANGE, topics=[MATCH],
                                     fromBlock=hex(start), toBlock=hex(end))])
    seen = time.time_ns() // 1_000_000
    db.execute('PRAGMA journal_mode=WAL')
    db.execute('''CREATE TABLE IF NOT EXISTS matches(tx TEXT,idx INTEGER,wallet TEXT,token TEXT,
        side TEXT,price TEXT,size TEXT,ts INTEGER,block_hash TEXT,height INTEGER,seen_ms INTEGER,
        raw TEXT,PRIMARY KEY(tx,idx))''')
    db.execute('CREATE INDEX IF NOT EXISTS matches_height ON matches(height)')
    inserted = 0
    with db:
        if headers is not None:
            db.execute('BEGIN IMMEDIATE')
            tip = checkpoint(db)
            if tip and tip != (start-1, headers[start]['parentHash']):
                raise ValueError('checkpoint changed or chain reorganized')
            for height, header in headers.items():
                if db.execute('SELECT 1 FROM matches WHERE height=? AND block_hash<>? LIMIT 1',
                              (height, header['hash'])).fetchone():
                    raise ValueError('existing event conflicts with header')
                db.execute('INSERT INTO verified_blocks VALUES(?,?,?)', (height, header['hash'], seen))
        for log in logs:
            row = decode(log)
            if not start <= row[-1] <= end:
                raise ValueError('unexpected block range')
            if headers is not None:
                header = headers[row[-1]]
                if row[-2] != header['hash'] or row[7] != int(header['timestamp'], 16):
                    raise ValueError('event does not match block header')
            elif db.execute("SELECT 1 FROM sqlite_master WHERE name='verified_blocks'").fetchone():
                if db.execute('SELECT 1 FROM verified_blocks WHERE height=? AND hash<>?',
                              (row[-1], row[-2])).fetchone():
                    raise ValueError('event conflicts with verified block')
            previous = db.execute('SELECT block_hash FROM matches WHERE tx=? AND idx=?', row[:2]).fetchone()
            if previous and previous[0] != row[-2]:
                raise ValueError('block hash changed; reconcile before continuing')
            inserted += db.execute('INSERT OR IGNORE INTO matches VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                                   (*row, seen, json.dumps(log))).rowcount
    return inserted


def checkpoint(db):
    return db.execute('SELECT height,hash FROM verified_blocks ORDER BY height DESC LIMIT 1').fetchone()


def advance(db, blocks, fetch=rpc):
    db.execute('CREATE TABLE IF NOT EXISTS verified_blocks(height INTEGER PRIMARY KEY,hash TEXT,seen_ms INTEGER)')
    tip = checkpoint(db)
    safe = int(fetch('eth_blockNumber', []), 16)-3
    start = tip[0]+1 if tip else safe-blocks+1
    end = min(start+blocks-1, safe)
    if start > end:
        return None
    headers = batch_headers(start, end) if fetch is rpc else {
        h: fetch('eth_getBlockByNumber', [hex(h), False]) for h in range(start, end+1)}
    parent = tip[1] if tip else None
    for height in range(start, end+1):
        header = headers[height]
        if (int(header['number'], 16) != height or int(header['timestamp'], 16) <= 0
                or not all(re.fullmatch('0x[0-9a-f]{64}', header[k]) for k in ('hash','parentHash'))
                or (parent and parent != header['parentHash'])):
            raise ValueError('broken header chain; stop for reconciliation')
        parent = header['hash']
    inserted = capture(db, start, end, fetch, headers=headers)
    return dict(start=start, end=end, inserted=inserted, remaining=safe-end)


def compare(db):
    # Ambiguous many-to-one identities are not evidence of independent fills.
    rows = db.execute('''WITH pairs AS (
        SELECT m.tx,m.wallet,m.token,m.side,m.price,m.size,t.price,t.size,m.seen_ms,t.first_seen_ms,
               count(*) OVER (PARTITION BY m.tx,m.wallet,m.token,m.side) AS n
        FROM matches m JOIN archive.trades t ON m.tx=t.tx AND m.wallet=t.wallet
        AND m.token=t.token AND m.side=t.side) SELECT * FROM pairs''')
    matched = mismatches = earlier = 0
    ambiguous = set()
    for tx,w,t,s,p,q,api_p,api_q,seen,api_seen,n in rows:
        if n > 1:
            ambiguous.add((tx,w,t,s))
        elif D(q) != D(api_q) or abs(D(p)-D(api_p)) > D('0.0000000001'):
            mismatches += 1
        else:
            matched += 1
            earlier += seen < api_seen
    return dict(stored=db.execute('SELECT count(*) FROM matches').fetchone()[0],
                matched=matched, mismatches=mismatches, ambiguous=len(ambiguous), rpc_seen_first=earlier)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--blocks', type=int, default=4)
    modes = p.add_mutually_exclusive_group()
    modes.add_argument('--end', type=int)
    modes.add_argument('--compare-only', action='store_true')
    modes.add_argument('--sync', type=int, metavar='BATCHES', help='resume checked block sequence')
    args = p.parse_args()
    if not 1 <= args.blocks <= 20:
        p.error('expected 1..20 blocks')
    if args.sync is not None and not 1 <= args.sync <= 20:
        p.error('expected 1..20 batches')
    archive = Path('data/trades.sqlite').resolve().as_uri()+'?mode=ro'
    with closing(sqlite3.connect('file:data/polygon.sqlite', uri=True, timeout=30)) as db:
        db.execute('ATTACH DATABASE ? AS archive', (archive,))
        if not args.compare_only:
            if int(rpc('eth_chainId', []),16) != 137:
                p.error('wrong chain')
        if args.sync:
            for i in range(args.sync):
                if i:
                    time.sleep(1)
                progress = advance(db, args.blocks)
                if not progress:
                    break
                print(json.dumps(progress), flush=True)
        elif not args.compare_only:
            head = int(rpc('eth_blockNumber', []),16)
            end = head-3 if args.end is None else args.end
            if not args.blocks <= end <= head-3:
                p.error('invalid range or too close to chain tip')
            print(f'end={end} inserted={capture(db, end-args.blocks+1, end)}')
        if not args.sync:
            print(json.dumps(compare(db)))


if __name__ == '__main__':
    main()
