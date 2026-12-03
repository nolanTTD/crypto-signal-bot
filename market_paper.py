"""Forward SOL/USD price experiments. Public quotes only; no order API.

Rules are frozen as v1 before activation. Each strategy has an independent
$1,000 simulated account. Never import history or manufacture a first trade.
"""
import time
from bot import ticker
from forward_paper import FEE, SLIPPAGE, START_CASH, ORDER_BUDGET, valid_quote

STRATEGIES = ('momentum_v1', 'dip_recovery_v1')
WINDOW = 31  # thirty minutes of forward, roughly one-minute observations


def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS market_quotes(
      minute INTEGER PRIMARY KEY,received REAL,quoted REAL,bid REAL,ask REAL);
    CREATE TABLE IF NOT EXISTS market_accounts(
      strategy TEXT PRIMARY KEY,cash REAL,quantity REAL,entry REAL,opened REAL,
      cooldown_until REAL,equity REAL,peak REAL,max_drawdown REAL,last_reason TEXT);
    CREATE TABLE IF NOT EXISTS market_fills(
      strategy TEXT,minute INTEGER,side TEXT,quantity REAL,price REAL,fee REAL,
      at REAL,reason TEXT,net_pnl REAL,PRIMARY KEY(strategy,minute));
    CREATE TABLE IF NOT EXISTS market_meta(key TEXT PRIMARY KEY,value TEXT);
    ''')
    with db:
        for name in STRATEGIES:
            db.execute('INSERT OR IGNORE INTO market_accounts VALUES '
                       '(?,1000,0,0,0,0,1000,1000,0,?)', (name, 'warming_up'))


def entry_reason(strategy, samples):
    """Only the current executable quote can fill; past samples are context."""
    if len(samples) < WINDOW or samples[-1][0]-samples[0][0] < 1800:
        return 'warming_up'
    if any(b[0]-a[0] > 150 for a,b in zip(samples,samples[1:])):
        return 'warming_up_after_gap'
    mids = [(r[2]+r[3])/2 for r in samples]
    current = mids[-1]
    if strategy == 'momentum_v1':
        if current >= max(mids[:-1])*1.001 and current/mids[-11]-1 >= .005:
            return 'entry_momentum'
    elif strategy == 'dip_recovery_v1':
        average = sum(mids[:-1])/len(mids[:-1])
        low = min(mids[-11:-1])
        if low <= average*.985 and current >= low*1.003 and current < average:
            return 'entry_dip_recovery'
    return 'no_entry_signal'


def cycle(db, quote_fn=ticker, now=None):
    now = time.time() if now is None else now
    setup(db)
    q = quote_fn('SOL')
    bid,ask = valid_quote(q,now)
    quoted = float(q['at'])
    minute = int(now//60)
    fills = 0
    with db:
        db.execute('BEGIN IMMEDIATE')
        latest = db.execute('SELECT minute,received,quoted FROM market_quotes '
                            'ORDER BY minute DESC LIMIT 1').fetchone()
        if latest and (minute <= latest[0] or quoted <= latest[2]):
            return {'state':'waiting_for_next_quote','fills_added':0,**summary(db,now)}
        db.execute('INSERT INTO market_quotes VALUES (?,?,?,?,?)',
                   (minute,now,quoted,bid,ask))
        db.execute('INSERT OR IGNORE INTO market_meta VALUES (?,?)',('activated',str(now)))
        db.execute('INSERT OR IGNORE INTO market_meta VALUES (?,?)',
                   ('benchmark_quantity',str(START_CASH/(ask*(1+SLIPPAGE)*(1+FEE)))))
        for key,value in (('last_tick',now),('last_bid',bid),
                          ('quote_source',q.get('source','test_fixture'))):
            db.execute('INSERT OR REPLACE INTO market_meta VALUES (?,?)',(key,str(value)))
        samples = list(reversed(db.execute('SELECT received,quoted,bid,ask FROM market_quotes '
                                           'ORDER BY minute DESC LIMIT ?', (WINDOW,)).fetchall()))
        for account in db.execute('SELECT * FROM market_accounts').fetchall():
            name,cash,quantity,entry,opened,cooldown,equity,peak,drawdown,_ = account
            reason = 'holding' if quantity else entry_reason(name,samples)
            if quantity:
                ratio = bid/entry-1
                exit_reason = ('stop_loss' if ratio <= -.05 else 'take_profit' if ratio >= .08
                               else 'max_hold' if now-opened >= 86400 else None)
                if exit_reason:
                    price = bid*(1-SLIPPAGE)
                    fee = quantity*price*FEE
                    proceeds = quantity*price-fee
                    db.execute('INSERT INTO market_fills VALUES (?,?,?,?,?,?,?,?,?)',
                               (name,minute,'sell',quantity,price,fee,now,exit_reason,
                                proceeds-ORDER_BUDGET))
                    cash += proceeds
                    quantity,entry,opened,cooldown = 0.,0.,0.,now+1800
                    reason = exit_reason
                    fills += 1
            else:
                if cash <= 950:
                    reason = 'equity_loss_limit'
                elif cash < ORDER_BUDGET:
                    reason = 'insufficient_paper_cash'
                elif now < cooldown:
                    reason = 'cooldown'
                elif reason.startswith('entry_'):
                    price = ask*(1+SLIPPAGE)
                    quantity = ORDER_BUDGET/(price*(1+FEE))
                    fee = quantity*price*FEE
                    cash -= ORDER_BUDGET
                    entry,opened = price,now
                    db.execute('INSERT INTO market_fills VALUES (?,?,?,?,?,?,?,?,?)',
                               (name,minute,'buy',quantity,price,fee,now,reason,None))
                    fills += 1
            equity = cash+quantity*bid*(1-SLIPPAGE)*(1-FEE)
            peak = max(peak,equity)
            drawdown = max(drawdown,1-equity/peak)
            db.execute('UPDATE market_accounts SET cash=?,quantity=?,entry=?,opened=?,'
                       'cooldown_until=?,equity=?,peak=?,max_drawdown=?,last_reason=? '
                       'WHERE strategy=?',
                       (cash,quantity,entry,opened,cooldown,equity,peak,drawdown,reason,name))
        # Retain seven days of minute samples; fills and account state are durable.
        db.execute('DELETE FROM market_quotes WHERE minute<?',(minute-7*24*60,))
    return {'state':'running','fills_added':fills,**summary(db,now)}


def summary(db, now=None):
    now = time.time() if now is None else now
    meta = dict(db.execute('SELECT key,value FROM market_meta'))
    latest = db.execute('SELECT received,quoted FROM market_quotes ORDER BY minute DESC LIMIT 1').fetchone()
    samples = list(reversed(db.execute('SELECT received FROM market_quotes ORDER BY minute DESC '
                                       'LIMIT ?', (WINDOW,)).fetchall()))
    continuous = 0
    for r in reversed(samples):
        if continuous and previous-r[0] > 150:
            break
        continuous += 1
        previous = r[0]
    accounts = []
    for name,cash,quantity,entry,opened,cooldown,equity,peak,drawdown,reason in db.execute(
            'SELECT * FROM market_accounts ORDER BY strategy'):
        count,closed,pnl,fees = db.execute(
            'SELECT COUNT(*),COUNT(net_pnl),COALESCE(SUM(net_pnl),0),COALESCE(SUM(fee),0) '
            'FROM market_fills WHERE strategy=?',(name,)).fetchone()
        accounts.append({'strategy':name,'initial_cash_usd':START_CASH,
                         'cash_usd':cash,'equity_usd':equity,'net_pnl_usd':equity-START_CASH,
                         'simulated_fills':count,'closed_round_trips':closed,
                         'realized_pnl_usd':pnl,'fees_paid_usd':fees,
                         'open_positions':int(quantity>0),'max_drawdown_pct':drawdown*100,
                         'last_decision':reason})
    benchmark = (float(meta['benchmark_quantity'])*float(meta['last_bid'])*(1-SLIPPAGE)*(1-FEE)
                 if 'benchmark_quantity' in meta else None)
    return {'mode':'paper_only','asset':'SOL/USD','live_execution':False,
            'activated':float(meta['activated']) if 'activated' in meta else None,
            'last_quote_at':latest[1] if latest else None,
            'quote_age_seconds':now-latest[1] if latest else None,
            'continuous_samples':continuous,'warmup_samples_required':WINDOW,
            'quote_source':meta.get('quote_source'),'fee_rate':FEE,'slippage_rate':SLIPPAGE,
            'cash_benchmark_usd':START_CASH,'buy_hold_liquidation_equity_usd':benchmark,
            'strategies':accounts}
