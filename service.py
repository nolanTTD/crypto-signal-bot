"""Hosted research collector. Public endpoints expose no portfolio or credentials."""
import hmac
import json
import os
import signal
import re
import shutil
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from helius_feed import collect
from recent_feed import collect_recent, plan, setup as recent_setup
from discovery import discover, screen, setup
from forward_paper import cycle as paper_cycle, summary as paper_summary
from market_paper import cycle as market_paper_cycle
from arbitrage_paper import cycle as arbitrage_paper_cycle

STOP = threading.Event()
STATE = {'mode': 'research-only', 'live_execution': False, 'collection': 'waiting',
         'last_success': None, 'last_error': None, 'new_transactions': 0}
LOCK = threading.Lock()


def prerequisites():
    missing = []
    if not os.environ.get('HELIUS_API_KEY', '').strip():
        missing.append('HELIUS_API_KEY')
    wallets = list(dict.fromkeys(w.strip() for w in os.environ.get('WATCH_WALLETS', '').split(',') if w.strip()))
    if not wallets and os.environ.get('DISCOVERY_ENABLED') != 'true':
        missing.append('WATCH_WALLETS_OR_DISCOVERY_ENABLED')
    if len(wallets) > 5:
        missing.append('WATCH_WALLETS_MAX_5')
    # Collector deliberately refuses ephemeral storage on the hosted service.
    if not os.path.ismount('/var/data'):
        missing.append('PERSISTENT_DISK_AT_/var/data')
    return missing, wallets


def snapshot():
    with LOCK:
        result = dict(STATE)
    result['missing_configuration'], _ = prerequisites()
    result['paper_strategy_loop'] = 'enabled' if os.environ.get('PAPER_ENABLED') == 'true' else 'disabled'
    result['arbitrage_paper_loop'] = ('enabled' if os.environ.get('PAPER_ENABLED') == 'true'
                                      and os.environ.get('ARBITRAGE_PAPER_ENABLED', 'true') == 'true'
                                      else 'disabled')
    return result


def safe_error(exc, stage):
    code = type(exc).__name__
    if isinstance(exc, sqlite3.Error):
        code = getattr(exc, 'sqlite_errorname', 'SQLITE_ERROR')
    elif isinstance(exc, RuntimeError):
        match = re.match(r'^Helius HTTP ([0-9]{3});', str(exc))
        if match:
            code = 'HELIUS_HTTP_' + match[1]
        elif str(exc) == 'LOW_STORAGE':
            code = 'LOW_STORAGE'
    result = {'stage':stage, 'code':code}
    try:
        disk = shutil.disk_usage('/var/data')
        result.update(disk_free_bytes=disk.free, disk_total_bytes=disk.total)
    except OSError:
        pass
    return result


def loop():
    while not STOP.is_set():
        missing, wallets = prerequisites()
        with LOCK:
            STATE['collection'] = 'waiting_for_configuration' if missing else 'collecting'
        if not missing:
            stage = 'database_open'
            try:
                count = 0
                gaps = False
                wallet_errors = []
                successful_wallets = 0
                if shutil.disk_usage('/var/data').free < 32*1024*1024:
                    raise RuntimeError('LOW_STORAGE')
                with sqlite3.connect('/var/data/research.sqlite3', timeout=30) as db:
                    stage = 'database_setup'
                    setup(db)
                    if not wallets:
                        stage = 'discovery'
                        wallets = discover(db, os.environ['HELIUS_API_KEY'])
                    recent_setup(db)
                    tasks=plan(db,wallets)
                    recent_checks=[]
                    for lane,wallet in tasks:
                        if STOP.is_set():
                            break
                        stage = 'wallet_collection'
                        try:
                            if lane=='recent':
                                r=collect_recent(db,wallet,os.environ['HELIUS_API_KEY'])
                                recent_checks.append(r)
                            else:
                                r=collect(db,wallet,os.environ['HELIUS_API_KEY'],max_pages=1)
                            count += r['new_transactions']
                            successful_wallets += 1
                        except Exception as exc:
                            wallet_errors.append(safe_error(exc,stage))
                    stage = 'wallet_screening'
                    reports = screen(db, wallets)
                    persisted = db.execute('SELECT COUNT(*) FROM raw_helius').fetchone()[0] if wallets else 0
                    has_sweeps=db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='helius_sweep'").fetchone()
                    pending_scans = db.execute('SELECT COUNT(*) FROM helius_sweep').fetchone()[0] if has_sweeps else 0
                    gaps=bool(pending_scans)
                    recent_status=[{'checked_at':r[0],'latest_tx_at':r[1],'recent_covered':bool(r[2]),'missed_recent_windows':r[3]} for r in db.execute('SELECT checked,latest_tx,covered,missed_windows FROM recent_heads')]
                    recent_ready=sum(r['recent_covered'] and time.time()-r['checked_at']<=7200 for r in recent_status)
                    meta = dict(db.execute('SELECT key,value FROM discovery_meta')) if os.environ.get('DISCOVERY_ENABLED') == 'true' else {}
                with LOCK:
                    STATE.update(collection=('partial_error' if wallet_errors else (('discovery_error' if int(meta.get('seed_request_errors', 0)) else 'no_candidates') if not wallets else ('history_gap' if gaps else 'caught_up'))),
                                 last_success=time.time() if successful_wallets else STATE.get('last_success'),
                                 last_error='Discovery requests failed' if int(meta.get('seed_request_errors',0)) else None)
                    STATE['new_transactions'] += count
                    STATE['wallet_reports'] = reports
                    STATE['wallet_errors'] = wallet_errors
                    STATE['persisted_transactions'] = persisted
                    STATE['pending_gap_scans'] = pending_scans
                    STATE['discovery'] = meta
                    STATE['recent_coverage'] = recent_status
                    STATE['recent_ready_wallets'] = recent_ready
                    STATE['entry_policy']='per_signal_recent_overlap; historical gaps retained'
                print(json.dumps({'event':'research_cycle', 'wallet_count':len(wallets),
                                  'new_transactions':count, 'history_gap':gaps,
                                  'qualified_wallets':0, 'wallet_errors':wallet_errors, 'decoded_swaps':sum(r['decoded_swaps'] for r in reports),
                                  'persisted_transactions':persisted, 'pending_gap_scans':pending_scans,
                                  'recent_ready_wallets':recent_ready, 'provider_requests_reserved':len(tasks),
                                  'recent_checks':recent_checks}), flush=True)
            except Exception as exc:
                # Third-party and database exceptions may contain URLs or data.
                with LOCK:
                    STATE.update(collection='error', last_error=safe_error(exc,stage))
                print(json.dumps({'event':'research_error', **safe_error(exc,stage)}), flush=True)
        STOP.wait(3600)


def paper_loop():
    while not STOP.is_set():
        if os.environ.get('PAPER_ENABLED') == 'true' and os.path.ismount('/var/data'):
            try:
                with sqlite3.connect('file:/var/data/research.sqlite3?mode=ro', uri=True,
                                     timeout=30) as raw:
                    with sqlite3.connect('/var/data/forward_paper.sqlite3',timeout=30) as paper:
                        result = paper_cycle(raw,paper,recent_only=True)
                        report = paper_summary(paper)
                with LOCK:
                    STATE['paper'] = report
                    STATE['paper_error'] = None
                print(json.dumps({'event':'paper_cycle', 'state':result['state'],
                                  'fills_added':result['fills_added'],
                                  'simulated_fills':report['simulated_fills'],
                                  'equity_usd':report['equity_usd'],
                                  'signal_source':'recent_overlap_verified',
                                  'entry_decisions':report['decisions'],
                                  'live_execution':False}),flush=True)
            except Exception as exc:
                error = safe_error(exc,'paper_cycle')
                with LOCK:
                    STATE['paper_error'] = error
                print(json.dumps({'event':'paper_error', **error}),flush=True)
        STOP.wait(60)


def market_paper_loop():
    # Separate ledger and failure boundary from wallet research and paper fills.
    while not STOP.is_set():
        if os.environ.get('PAPER_ENABLED') == 'true' and os.path.ismount('/var/data'):
            try:
                with sqlite3.connect('/var/data/market_paper.sqlite3',timeout=30) as db:
                    report = market_paper_cycle(db)
                with LOCK:
                    STATE['market_paper'] = report
                    STATE['market_paper_error'] = None
                print(json.dumps({'event':'market_paper_cycle',**report}),flush=True)
            except Exception as exc:
                error = safe_error(exc,'market_paper_cycle')
                with LOCK:
                    STATE['market_paper_error'] = error
                print(json.dumps({'event':'market_paper_error',**error}),flush=True)
        STOP.wait(60)


def arbitrage_paper_loop():
    # Independent ledger and failure boundary. Public quotes only; no order API.
    while not STOP.is_set():
        if (os.environ.get('PAPER_ENABLED') == 'true'
                and os.environ.get('ARBITRAGE_PAPER_ENABLED', 'true') == 'true'
                and os.path.ismount('/var/data')):
            try:
                with sqlite3.connect('/var/data/arbitrage_paper.sqlite3', timeout=30) as db:
                    report = arbitrage_paper_cycle(db)
                with LOCK:
                    STATE['arbitrage_paper'] = report
                    STATE['arbitrage_paper_error'] = None
                print(json.dumps({'event': 'arbitrage_paper_cycle', **report}), flush=True)
            except Exception as exc:
                error = safe_error(exc, 'arbitrage_paper_cycle')
                with LOCK:
                    STATE['arbitrage_paper_error'] = error
                print(json.dumps({'event': 'arbitrage_paper_error', **error}), flush=True)
        STOP.wait(60)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path in ('/', '/health'):
            # Process health only; NOT a claim of feed or strategy readiness.
            code, data = 200, {'service': 'crypto-signal-research', 'process': 'running',
                               'live_trading': False, 'feed_status': 'use authenticated /status'}
        elif self.path == '/status':
            token = os.environ.get('STATUS_TOKEN', '')
            supplied = self.headers.get('Authorization', '')
            if not token or not hmac.compare_digest(supplied, 'Bearer '+token):
                code, data = 401, {'error': 'Authentication required'}
            else:
                code, data = 200, snapshot()
        else:
            code, data = 404, {'error': 'Not found'}
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass  # Never log request paths, headers, or query-string credentials.


def main():
    server = ThreadingHTTPServer(('0.0.0.0', int(os.environ.get('PORT', '10000'))), Handler)
    worker = threading.Thread(target=loop, daemon=True)
    worker.start()
    paper_worker = threading.Thread(target=paper_loop, daemon=True)
    paper_worker.start()
    market_worker = threading.Thread(target=market_paper_loop, daemon=True)
    market_worker.start()
    arbitrage_worker = threading.Thread(target=arbitrage_paper_loop, daemon=True)
    arbitrage_worker.start()
    def terminate(*_):
        STOP.set()
        threading.Thread(target=server.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    print('Research service started; live trading is not implemented', flush=True)
    try:
        server.serve_forever()
    finally:
        STOP.set()
        worker.join(timeout=20)
        paper_worker.join(timeout=5)
        market_worker.join(timeout=5)
        arbitrage_worker.join(timeout=5)
        server.server_close()


if __name__ == '__main__':
    main()
