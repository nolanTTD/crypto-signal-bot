"""Forward-only SOL/USD paper experiment. No authenticated or live trading API."""
import json
import math
import sqlite3
import time
from bot import ticker
from discovery import decode, SOL, USDC

FEE = .006
SLIPPAGE = .001
START_CASH = 1000.
ORDER_BUDGET = 50.


def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS forward_meta(key TEXT PRIMARY KEY,value TEXT);
    CREATE TABLE IF NOT EXISTS forward_signals(id TEXT PRIMARY KEY,at REAL,reason TEXT);
    CREATE TABLE IF NOT EXISTS forward_fills(
      id TEXT PRIMARY KEY,side TEXT,quantity REAL,price REAL,fee REAL,at REAL,reason TEXT);
    CREATE TABLE IF NOT EXISTS forward_position(
      singleton INTEGER PRIMARY KEY CHECK(singleton=1),quantity REAL,entry REAL,
      opened REAL,source_wallet TEXT);
    INSERT OR IGNORE INTO forward_meta VALUES('cash','1000');
    ''')


def valid_quote(q, now):
    bid, ask, at = float(q['bid']), float(q['ask']), float(q['at'])
    if not all(math.isfinite(n) for n in (bid,ask,at)) or min(bid,ask)<=0:
        raise ValueError('invalid_quote')
    if not 0 <= now-at <= 30 or bid>ask or (ask-bid)/ask>.01:
        raise ValueError('stale_or_wide_quote')
    return bid,ask


def meta(db,key):
    row=db.execute('SELECT value FROM forward_meta WHERE key=?',(key,)).fetchone()
    return row[0] if row else None


def put(db,key,value):
    db.execute('INSERT OR REPLACE INTO forward_meta VALUES (?,?)',(key,str(value)))


def close_position(db, position, bid, now, reason, fill_id):
    quantity=position[0]
    price=bid*(1-SLIPPAGE)
    fee=quantity*price*FEE
    cash=float(meta(db,'cash'))+quantity*price-fee
    db.execute('INSERT INTO forward_fills VALUES (?,?,?,?,?,?,?)',
               (fill_id,'sell',quantity,price,fee,now,reason))
    db.execute('DELETE FROM forward_position')
    put(db,'cash',cash)


def cycle(raw, paper, quote_fn=ticker, now=None, feed_ok=True, recent_only=False):
    """One research tick. Historical rows never become forward trades.

    Experimental source-wallet signals only; candidate wallets are not qualified
    investors or proven profitable. Contract mapping is restricted to SOL/USDC.
    USD quotes are independent public reference quotes, not Crypto.com execution.
    """
    now=time.time() if now is None else now
    setup(paper)
    source='recent_signals' if recent_only else 'raw_helius'
    cursor_key='recent_cursor' if recent_only else 'cursor'
    source_ready=bool(raw.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(source,)).fetchone())
    last=raw.execute('SELECT COALESCE(MAX(rowid),0) FROM '+source).fetchone()[0] if source_ready else 0
    if meta(paper,'activated') is None:
        with paper:
            put(paper,'activated',now)
            put(paper,cursor_key,last)
        return {'state':'activated_waiting_for_new_signals','fills_added':0}
    # Do not consume any signal when reference quotes are unavailable or invalid.
    q=quote_fn('SOL')
    bid,ask=valid_quote(q,now)
    if meta(paper,cursor_key) is None:
        with paper:
            put(paper,cursor_key,last)
    cursor=int(meta(paper,cursor_key))
    rows=raw.execute('SELECT rowid,wallet,signature,observed,payload FROM '+source+
                     ' WHERE rowid>? ORDER BY rowid LIMIT 1000',(cursor,)).fetchall() if source_ready else []
    added=0
    with paper:
        paper.execute('BEGIN IMMEDIATE')
        position=paper.execute('SELECT quantity,entry,opened,source_wallet FROM forward_position').fetchone()
        if position:
            ratio=bid/position[1]-1
            reason=('stop_loss' if ratio<=-.05 else 'take_profit' if ratio>=.08
                    else 'max_hold' if now-position[2]>=86400 else None)
            if reason:
                close_position(paper,position,bid,now,reason,'exit:'+str(now))
                added+=1
        for rowid,wallet,signature,observed,payload in rows:
            signal_id=wallet+':'+signature
            if paper.execute('SELECT 1 FROM forward_signals WHERE id=?',(signal_id,)).fetchone():
                put(paper,cursor_key,rowid)
                continue
            try:
                fill,reason=decode(json.loads(payload),wallet)
            except (ValueError,TypeError,AttributeError,KeyError,ArithmeticError):
                fill,reason=None,'malformed_transaction'
            if fill:
                reason=None
                if fill['at']<float(meta(paper,'activated')):
                    reason='pre_activation_transaction'
                elif not 0<=now-fill['at']<=300 or not fill['at']<=observed<=now:
                    reason='stale_or_future_signal'
                elif fill['asset']!=SOL or fill['quote_asset']!=USDC:
                    reason='outside_sol_usdc_allowlist'
                elif not feed_ok:
                    reason='collection_not_healthy'
                else:
                    position=paper.execute('SELECT quantity,entry,opened,source_wallet FROM forward_position').fetchone()
                    cash=float(meta(paper,'cash'))
                    equity=cash+(position[0]*bid*(1-SLIPPAGE)*(1-FEE) if position else 0)
                    if fill['side']=='buy':
                        if position:
                            reason='position_already_open'
                        elif equity<=950:
                            reason='equity_loss_limit'
                        elif cash<ORDER_BUDGET:
                            reason='insufficient_paper_cash'
                        else:
                            price=ask*(1+SLIPPAGE)
                            quantity=ORDER_BUDGET/(price*(1+FEE))
                            fee=quantity*price*FEE
                            paper.execute('INSERT INTO forward_position VALUES (1,?,?,?,?)',
                                          (quantity,price,now,wallet))
                            paper.execute('INSERT INTO forward_fills VALUES (?,?,?,?,?,?,?)',
                                          (signal_id,'buy',quantity,price,fee,now,'wallet_sol_buy'))
                            put(paper,'cash',cash-ORDER_BUDGET)
                            added+=1;reason='paper_buy'
                    elif position and position[3]==wallet:
                        close_position(paper,position,bid,now,'source_wallet_sell',signal_id)
                        added+=1;reason='paper_sell'
                    else:
                        reason='no_matching_owned_position'
            paper.execute('INSERT INTO forward_signals VALUES (?,?,?)',(signal_id,now,reason or 'rejected'))
            put(paper,cursor_key,rowid)
        cash=float(meta(paper,'cash'))
        position=paper.execute('SELECT quantity,entry,opened,source_wallet FROM forward_position').fetchone()
        equity=cash+(position[0]*bid*(1-SLIPPAGE)*(1-FEE) if position else 0)
        put(paper,'last_tick',now);put(paper,'equity',equity)
        put(paper,'last_quote_source',q.get('source','test_fixture'))
    return {'state':'running','fills_added':added,'equity_usd':equity}


def summary(db):
    setup(db)
    return {'mode':'paper_only','strategy':'experimental_follow_SOL_USDC',
            'starting_cash_usd':START_CASH,'cash_usd':float(meta(db,'cash')),
            'equity_usd':float(meta(db,'equity') or meta(db,'cash')),
            'last_tick':meta(db,'last_tick'), 'activated':meta(db,'activated'),
            'simulated_fills':db.execute('SELECT COUNT(*) FROM forward_fills').fetchone()[0],
            'open_positions':db.execute('SELECT COUNT(*) FROM forward_position').fetchone()[0],
            'decisions':dict(db.execute('SELECT reason,COUNT(*) FROM forward_signals GROUP BY reason')),
            'quote_source':meta(db,'last_quote_source'),
            'fee_rate':FEE,'slippage_rate':SLIPPAGE,'live_execution':False}
