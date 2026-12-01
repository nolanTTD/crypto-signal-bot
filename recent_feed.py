"""Recent overlap proofs independent of retained historical sweep checkpoints."""
import json
import math
import time
from helius_feed import history


def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS raw_helius(wallet TEXT,signature TEXT,observed REAL,
      payload TEXT,PRIMARY KEY(wallet,signature));
    CREATE TABLE IF NOT EXISTS recent_heads(wallet TEXT PRIMARY KEY,head TEXT,
      checked REAL,latest_tx REAL,covered INTEGER,missed_windows INTEGER);
    CREATE TABLE IF NOT EXISTS recent_signals(wallet TEXT,signature TEXT,
      observed REAL,payload TEXT,PRIMARY KEY(wallet,signature));
    CREATE TABLE IF NOT EXISTS recent_budget(slot INTEGER PRIMARY KEY);
    ''')


def collect_recent(db,wallet,key,fetch=history,now=None):
    setup(db)
    now=time.time() if now is None else now
    prior=db.execute('SELECT head,checked,latest_tx,covered,missed_windows FROM recent_heads '
                     'WHERE wallet=?',(wallet,)).fetchone()
    # Latest page always; never allow a legacy backfill checkpoint to redirect it.
    rows=fetch(wallet,key,None)
    if not isinstance(rows,list) or any(not isinstance(r,dict) or not isinstance(r.get('signature'),str)
                                       or not r['signature'] for r in rows):
        raise ValueError('invalid_recent_page')
    sigs=[r['signature'] for r in rows]
    if len(sigs)!=len(set(sigs)):
        raise ValueError('duplicate_recent_page')
    # An empty page after a nonempty baseline is inconclusive, not overlap proof.
    covered=bool(prior and prior[0] and prior[0] in sigs)
    boundary=sigs.index(prior[0]) if covered else len(rows)
    new=rows[:boundary]
    latest=rows[0].get('timestamp') if rows else (prior[2] if prior else None)
    if latest is not None:
        latest=float(latest)
        if not math.isfinite(latest) or latest>now:
            raise ValueError('invalid_recent_timestamp')
    missed=(prior[4] if prior else 0)+int(bool(prior and not covered))
    inserted=0;eligible=0
    with db:
        for tx in rows:
            inserted+=db.execute('INSERT OR IGNORE INTO raw_helius VALUES (?,?,?,?)',
                                (wallet,tx['signature'],now,json.dumps(tx))).rowcount
        if covered:
            # Reverse provider order so multiple same-wallet buys/sells keep order.
            for tx in reversed(new):
                eligible+=db.execute('INSERT OR IGNORE INTO recent_signals VALUES (?,?,?,?)',
                                     (wallet,tx['signature'],now,json.dumps(tx))).rowcount
        db.execute('INSERT OR REPLACE INTO recent_heads VALUES (?,?,?,?,?,?)',
                   (wallet,sigs[0] if sigs else (prior[0] if prior else None),now,latest,
                    int(covered),missed))
    return {'new_transactions':inserted,'recent_covered':covered,'proof_signals':eligible,
            'missed_recent_windows':missed,'checked_at':now,'latest_tx_at':latest,
            'latest_tx_age_seconds':None if latest is None else now-latest,
            'full_history_verified':False}


def plan(db,wallets,now=None):
    """Reserve five hourly request slots durably, including across restarts.

    At most one slot resumes legacy history; others refresh heads fairly.
    No retries within an hour, including after provider failures.
    """
    setup(db)
    now=time.time() if now is None else now
    hour=int(now//3600)
    with db:
        if db.execute('SELECT 1 FROM recent_budget WHERE slot=?',(hour,)).fetchone():
            return []
        db.execute('INSERT INTO recent_budget VALUES (?)',(hour,))
    wallets=list(dict.fromkeys(wallets))
    if not wallets:return []
    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    pending=[w for w in wallets if 'helius_sweep' in tables and db.execute(
        'SELECT 1 FROM helius_sweep WHERE wallet=?',(w,)).fetchone()]
    backfill=pending[hour%len(pending)] if pending else None
    checked={r[0]:r[1] for r in db.execute('SELECT wallet,checked FROM recent_heads')}
    ordered=sorted(wallets,key=lambda w:(checked.get(w,-1),w))
    tasks=[('recent',w) for w in ordered[:4 if backfill else 5]]
    if backfill:tasks.append(('backfill',backfill))
    return tasks
