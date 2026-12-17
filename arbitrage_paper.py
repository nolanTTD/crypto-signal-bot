"""Cross-venue spot arbitrage paper experiment.

This module deliberately has no authenticated exchange or order endpoint.  It
compares public bid/ask quotes, then simulates both legs against pre-positioned
cash and inventory on each venue.  There are no transfers, shorts, leverage,
or forced trades; inventory imbalance therefore becomes a visible blocker.
"""
import json
import math
import time
from datetime import datetime
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ASSET = 'SOL'
COINBASE_PRODUCT = 'SOL-USDT'
CRYPTO_COM_INSTRUMENT = 'SOL_USDT'
VENUES = ('coinbase', 'crypto_com')
START_CAPITAL = 1000.0
ORDER_NOTIONAL = 50.0
FEE = 0.006                 # conservative research assumption per leg
SLIPPAGE = 0.001            # adverse execution per leg
MIN_NET_EDGE = 0.0025       # 0.25% after both legs' costs
MAX_QUOTE_AGE = 30.0
MAX_SPREAD = 0.01
COOLDOWN = 30.0


def _positive(value, name):
    value = float(value)
    if not math.isfinite(value) or value <= 0:
        raise ValueError('Invalid '+name)
    return value


def _request_json(url):
    req = Request(url, headers={'User-Agent': 'crypto-signal-research/0.1'})
    with urlopen(req, timeout=10) as response:
        return json.load(response)


def coinbase_quote(asset=ASSET):
    """Return a public Coinbase USD/USDT spot quote; no credentials."""
    if asset != ASSET:
        raise ValueError('Arbitrage asset is SOL only')
    r = _request_json('https://api.exchange.coinbase.com/products/'+COINBASE_PRODUCT+'/ticker')
    at = datetime.fromisoformat(r['time'].replace('Z', '+00:00')).timestamp()
    return {'venue': 'coinbase', 'bid': _positive(r['bid'], 'bid'),
            'ask': _positive(r['ask'], 'ask'), 'at': at,
            'source': 'Coinbase public ticker'}


def crypto_com_quote(asset=ASSET):
    """Return Crypto.com Exchange's public top-of-book quote; no credentials."""
    if asset != ASSET:
        raise ValueError('Arbitrage asset is SOL only')
    query = urlencode({'instrument_name': CRYPTO_COM_INSTRUMENT, 'depth': '1'})
    r = _request_json('https://api.crypto.com/exchange/v1/public/get-book?'+query)
    if r.get('code') != 0:
        raise ValueError('Crypto.com public book error')
    data = (r.get('result') or {}).get('data') or []
    if not data or not data[0].get('bids') or not data[0].get('asks'):
        raise ValueError('Crypto.com public book empty')
    row = data[0]
    return {'venue': 'crypto_com', 'bid': _positive(row['bids'][0][0], 'bid'),
            'ask': _positive(row['asks'][0][0], 'ask'),
            'at': _positive(row.get('t', 0), 'quote timestamp')/1000.0,
            'source': 'Crypto.com public get-book'}


def public_quotes(asset=ASSET):
    """Fetch both venues without using API keys or private account state."""
    return {'coinbase': coinbase_quote(asset), 'crypto_com': crypto_com_quote(asset)}


def _validate_quote(q, now):
    if not isinstance(q, dict):
        raise ValueError('Malformed quote')
    bid, ask = _positive(q['bid'], 'bid'), _positive(q['ask'], 'ask')
    at = float(q['at'])
    if not math.isfinite(at) or at > now or now-at > MAX_QUOTE_AGE:
        raise ValueError('stale_or_future_quote')
    if bid > ask or (ask-bid)/ask > MAX_SPREAD:
        raise ValueError('crossed_or_wide_quote')
    return {'bid': bid, 'ask': ask, 'at': at, 'source': q.get('source', 'fixture')}


def setup(db):
    db.executescript('''
    CREATE TABLE IF NOT EXISTS arb_quotes(
      received REAL, venue TEXT, quoted REAL, bid REAL, ask REAL,
      source TEXT, PRIMARY KEY(venue,quoted));
    CREATE TABLE IF NOT EXISTS arb_accounts(
      venue TEXT PRIMARY KEY, quote_cash REAL, base_qty REAL,
      equity REAL, peak REAL, max_drawdown REAL);
    CREATE TABLE IF NOT EXISTS arb_trades(
      id INTEGER PRIMARY KEY AUTOINCREMENT, at REAL, buy_venue TEXT,
      sell_venue TEXT, quantity REAL, buy_price REAL, sell_price REAL,
      buy_fee REAL, sell_fee REAL, gross_pnl REAL, net_pnl REAL,
      edge_after_costs REAL, reason TEXT);
    CREATE TABLE IF NOT EXISTS arb_meta(key TEXT PRIMARY KEY,value TEXT);
    ''')


def _seed(db, quotes):
    if db.execute('SELECT COUNT(*) FROM arb_accounts').fetchone()[0]:
        return
    # $1,000 total is split evenly between two venues and between quote/base.
    per_venue = START_CAPITAL/len(VENUES)
    for venue in VENUES:
        midpoint = (quotes[venue]['bid']+quotes[venue]['ask'])/2
        db.execute('INSERT INTO arb_accounts VALUES (?,?,?,?,?,?)',
                   (venue, per_venue/2, (per_venue/2)/midpoint,
                    per_venue, per_venue, 0.0))
    db.execute('INSERT OR REPLACE INTO arb_meta VALUES (?,?)',
               ('activated', str(time.time())))


def _account_rows(db):
    return {r[0]: {'venue':r[0], 'quote_cash':r[1], 'base_qty':r[2],
                   'equity':r[3], 'peak':r[4], 'max_drawdown':r[5]}
            for r in db.execute('SELECT venue,quote_cash,base_qty,equity,peak,max_drawdown FROM arb_accounts')}


def _mark(db, quotes):
    accounts = _account_rows(db)
    for venue, a in accounts.items():
        mid = (quotes[venue]['bid']+quotes[venue]['ask'])/2
        equity = a['quote_cash'] + a['base_qty']*mid
        peak = max(a['peak'], equity)
        drawdown = max(a['max_drawdown'], 1-equity/peak if peak else 0)
        db.execute('UPDATE arb_accounts SET equity=?,peak=?,max_drawdown=? WHERE venue=?',
                   (equity, peak, drawdown, venue))


def _decision(db, quotes, now):
    meta = dict(db.execute('SELECT key,value FROM arb_meta'))
    if 'last_trade_at' in meta and now-float(meta['last_trade_at']) < COOLDOWN:
        return 'cooldown', None
    candidates = []
    for buy, sell in (('coinbase','crypto_com'), ('crypto_com','coinbase')):
        buy_q, sell_q = quotes[buy], quotes[sell]
        buy_exec = buy_q['ask']*(1+SLIPPAGE)
        sell_exec = sell_q['bid']*(1-SLIPPAGE)
        raw_edge = sell_q['bid']/buy_q['ask']-1
        net_edge = sell_exec*(1-FEE)/(buy_exec*(1+FEE))-1
        candidates.append((net_edge, buy, sell, buy_exec, sell_exec, raw_edge))
    candidates.sort(reverse=True)
    net_edge, buy, sell, buy_exec, sell_exec, raw_edge = candidates[0]
    if net_edge < MIN_NET_EDGE:
        return 'no_net_edge', {'net_edge':net_edge, 'raw_edge':raw_edge,
                               'buy_venue':buy, 'sell_venue':sell}
    accounts = _account_rows(db)
    buy_a, sell_a = accounts[buy], accounts[sell]
    notional = min(ORDER_NOTIONAL, buy_a['quote_cash']/(1+FEE))
    qty = notional/buy_exec
    if notional <= 0 or sell_a['base_qty']+1e-12 < qty:
        return 'inventory_or_cash_block', {'net_edge':net_edge, 'raw_edge':raw_edge,
                                           'buy_venue':buy, 'sell_venue':sell,
                                           'required_qty':qty,
                                           'available_base':sell_a['base_qty']}
    return 'arb_signal', {'net_edge':net_edge, 'raw_edge':raw_edge, 'buy_venue':buy,
                          'sell_venue':sell, 'buy_exec':buy_exec,
                          'sell_exec':sell_exec, 'notional':notional, 'qty':qty}


def cycle(db, quote_fn=public_quotes, now=None):
    setup(db)
    raw = quote_fn(ASSET)
    # Take the local timestamp after fetching both venues so normal network
    # latency cannot make a fresh exchange timestamp look like it is in the
    # future. Fixture callers may still provide an explicit deterministic now.
    now = time.time() if now is None else now
    try:
        quotes = {venue: _validate_quote(raw[venue], now) for venue in VENUES}
    except (KeyError, TypeError, ValueError) as exc:
        # Stale or wide public data is an expected paper blocker, not a worker
        # crash. Keep it visible in the ledger and let the next cycle retry.
        code = str(exc).strip("'") or 'malformed_quote'
        with db:
            db.execute('INSERT OR REPLACE INTO arb_meta VALUES (?,?)',
                       ('last_cycle', now))
            db.execute('INSERT OR REPLACE INTO arb_meta VALUES (?,?)',
                       ('last_decision', 'invalid_quote'))
            db.execute('INSERT OR REPLACE INTO arb_meta VALUES (?,?)',
                       ('last_quote_error', code))
        return {'state':'waiting_for_valid_quotes','trades_added':0,
                **summary(db, now),'last_decision':'invalid_quote',
                'decision_details':{'quote_error':code}}
    with db:
        _seed(db, quotes)
        for venue, q in quotes.items():
            db.execute('INSERT OR IGNORE INTO arb_quotes VALUES (?,?,?,?,?,?)',
                       (now, venue, q['at'], q['bid'], q['ask'], q['source']))
        decision, details = _decision(db, quotes, now)
        trades_added = 0
        if decision == 'arb_signal':
            buy, sell = details['buy_venue'], details['sell_venue']
            qty, buy_exec, sell_exec = details['qty'], details['buy_exec'], details['sell_exec']
            buy_fee, sell_fee = qty*buy_exec*FEE, qty*sell_exec*FEE
            gross = qty*(sell_exec-buy_exec)
            net = gross-buy_fee-sell_fee
            accounts = _account_rows(db)
            a, b = accounts[buy], accounts[sell]
            a['quote_cash'] -= qty*buy_exec+buy_fee
            a['base_qty'] += qty
            b['quote_cash'] += qty*sell_exec-sell_fee
            b['base_qty'] -= qty
            db.execute('UPDATE arb_accounts SET quote_cash=?,base_qty=? WHERE venue=?',
                       (a['quote_cash'], a['base_qty'], buy))
            db.execute('UPDATE arb_accounts SET quote_cash=?,base_qty=? WHERE venue=?',
                       (b['quote_cash'], b['base_qty'], sell))
            db.execute('INSERT INTO arb_trades(at,buy_venue,sell_venue,quantity,buy_price,sell_price, '
                       'buy_fee,sell_fee,gross_pnl,net_pnl,edge_after_costs,reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)',
                       (now,buy,sell,qty,buy_exec,sell_exec,buy_fee,sell_fee,gross,net,
                        details['net_edge'],'simultaneous_spot_legs'))
            db.execute('INSERT OR REPLACE INTO arb_meta VALUES (?,?)',('last_trade_at',str(now)))
            trades_added = 1
        _mark(db, quotes)
        for key, value in (('last_cycle',now),('last_decision',decision),
                           ('last_coinbase_at',quotes['coinbase']['at']),
                           ('last_crypto_com_at',quotes['crypto_com']['at'])):
            db.execute('INSERT OR REPLACE INTO arb_meta VALUES (?,?)',(key,str(value)))
    return {'state':'running','trades_added':trades_added,**summary(db,now),
            'last_decision':decision,'decision_details':details}


def summary(db, now=None):
    now = time.time() if now is None else now
    setup(db)
    meta = dict(db.execute('SELECT key,value FROM arb_meta'))
    latest = {}
    for venue, quoted, received in db.execute(
            'SELECT venue,quoted,received FROM arb_quotes WHERE rowid IN '
            '(SELECT MAX(rowid) FROM arb_quotes GROUP BY venue)'):
        latest[venue] = {'quote_at':quoted, 'received_at':received,
                         'quote_age_seconds':now-quoted}
    accounts = _account_rows(db)
    total_equity = sum(a['equity'] for a in accounts.values())
    total_peak = sum(a['peak'] for a in accounts.values())
    trades, pnl, fees = db.execute(
        'SELECT COUNT(*),COALESCE(SUM(net_pnl),0),COALESCE(SUM(buy_fee+sell_fee),0) FROM arb_trades').fetchone()
    return {'mode':'paper_only','strategy':'cross_exchange_spot_arbitrage_v1',
            'asset':ASSET,'quote_unit':'USD/USDT normalized for paper only',
            'live_execution':False,'initial_capital_usd':START_CAPITAL,
            'order_notional_usd':ORDER_NOTIONAL,'fee_rate_per_leg':FEE,
            'slippage_rate_per_leg':SLIPPAGE,'minimum_net_edge':MIN_NET_EDGE,
            'quote_max_age_seconds':MAX_QUOTE_AGE,'max_spread_pct':MAX_SPREAD*100,
            'cooldown_seconds':COOLDOWN,'activated':float(meta['activated']) if 'activated' in meta else None,
            'quotes':latest,'simulated_fills':trades*2,'closed_round_trips':trades,
            'fees_paid_usd':fees,'net_equity_usd':total_equity,
            'net_equity_change_usd':total_equity-START_CAPITAL,
            'realized_pnl_usd':pnl,'observed_drawdown_pct':max(
                [a['max_drawdown'] for a in accounts.values()] or [0])*100,
            'accounts':list(accounts.values()),'last_decision':meta.get('last_decision'),
            'last_quote_error':meta.get('last_quote_error'),
            'unresolved_errors':[]}
