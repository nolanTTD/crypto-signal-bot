import json
import sqlite3
import unittest
from recent_feed import collect_recent, setup, plan
from forward_paper import cycle,summary
from discovery import SOL,USDC

W='A'*32
V='C'*32
T='B'*32


def tx(sig,at=1000,side='buy',wallet=W):
    return {'signature':sig,'timestamp':at,'type':'SWAP','feePayer':wallet,
            'tokenTransfers':[{'mint':SOL,'tokenAmount':1,
                'fromUserAccount':T if side=='buy' else wallet,
                'toUserAccount':wallet if side=='buy' else T},
                {'mint':USDC,'tokenAmount':100,
                 'fromUserAccount':wallet if side=='buy' else T,
                 'toUserAccount':T if side=='buy' else wallet}]}


class RecentTests(unittest.TestCase):
    def setUp(self):
        self.raw=sqlite3.connect(':memory:');self.paper=sqlite3.connect(':memory:')
        setup(self.raw)
        self.q=lambda _:dict(bid=99.9,ask=100,at=1010)
        cycle(self.raw,self.paper,self.q,1000,recent_only=True)

    def tearDown(self):
        self.raw.close();self.paper.close()

    def poll(self,rows,now=1010,wallet=W):
        calls=[]
        def fetch(w,k,b):calls.append(b);return rows
        r=collect_recent(self.raw,wallet,'key',fetch,now)
        self.assertEqual(calls,[None]);return r

    def test_baseline_and_gap_do_not_produce_signals(self):
        self.assertFalse(self.poll([tx('a')])['recent_covered'])
        self.assertFalse(self.poll([tx('b')])['recent_covered'])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.assertEqual(summary(self.paper)['simulated_fills'],0)
        self.assertEqual(self.raw.execute('SELECT missed_windows FROM recent_heads').fetchone()[0],1)

    def test_recent_buy_and_sell_work_with_other_wallet_history_gap(self):
        self.raw.executescript("CREATE TABLE helius_sweep(wallet TEXT PRIMARY KEY,target TEXT,newest TEXT,before_sig TEXT); INSERT INTO helius_sweep VALUES('other','old','new','middle');")
        self.poll([tx('a')])
        self.assertTrue(self.poll([tx('b',1010),tx('a')])['recent_covered'])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.assertEqual(summary(self.paper)['simulated_fills'],1)
        self.poll([tx('c',1010,'sell'),tx('b',1010),tx('a')])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.assertEqual(summary(self.paper)['simulated_fills'],2)
        self.assertEqual(summary(self.paper)['open_positions'],0)
        self.assertLess(summary(self.paper)['equity_usd'],1000)
        self.assertEqual(self.raw.execute('SELECT before_sig FROM helius_sweep').fetchone()[0],'middle')

    def test_nonoverlap_reanchors_without_certifying_missing_window(self):
        self.poll([tx('a')]);self.poll([tx('b')])
        r=self.poll([tx('c',1010),tx('b')])
        self.assertTrue(r['recent_covered']);self.assertEqual(r['missed_recent_windows'],1)
        self.assertEqual(self.raw.execute('SELECT signature FROM recent_signals').fetchall(),[('c',)])

    def test_failure_does_not_advance_head(self):
        self.poll([tx('a')])
        prior=self.raw.execute('SELECT * FROM recent_heads').fetchall()
        def fail(*a):raise RuntimeError('timeout')
        with self.assertRaises(RuntimeError):collect_recent(self.raw,W,'key',fail,1010)
        self.assertEqual(self.raw.execute('SELECT * FROM recent_heads').fetchall(),prior)
        self.assertEqual(self.raw.execute('SELECT COUNT(*) FROM recent_signals').fetchone()[0],0)

    def test_duplicate_and_empty_page_fail_closed(self):
        self.poll([tx('a')])
        with self.assertRaises(ValueError):self.poll([tx('b'),tx('b')])
        self.assertFalse(self.poll([])['recent_covered'])
        self.assertEqual(self.raw.execute('SELECT COUNT(*) FROM recent_signals').fetchone()[0],0)

    def test_timestamp_rejected_without_updating_head(self):
        for stamp in [float('nan'),float('inf'),999999]:
            with self.assertRaises(ValueError):self.poll([tx('a',stamp)])
        self.assertEqual(self.raw.execute('SELECT COUNT(*) FROM recent_heads').fetchone()[0],0)

    def test_restart_idempotent_and_old_backfill_never_becomes_signal(self):
        self.raw.execute('INSERT INTO raw_helius VALUES (?,?,?,?)',(W,'old',1010,json.dumps(tx('old',1010))))
        self.raw.commit()
        self.poll([tx('a')]);self.poll([tx('b',1010),tx('a')])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.poll([tx('b',1010),tx('a')])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.assertEqual(summary(self.paper)['simulated_fills'],1)
        self.assertEqual(self.raw.execute('SELECT signature FROM recent_signals').fetchall(),[('b',)])

    def test_same_page_buy_then_sell_keeps_chronology(self):
        self.poll([tx('a')])
        self.poll([tx('sell',1010,'sell'),tx('buy',1009),tx('a')])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.assertEqual(summary(self.paper)['simulated_fills'],2)
        self.assertEqual(summary(self.paper)['open_positions'],0)

    def test_stale_proven_rows_cannot_trade(self):
        self.poll([tx('a',1)])
        self.poll([tx('b',2),tx('a',1)])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.assertEqual(summary(self.paper)['simulated_fills'],0)

    def test_hourly_request_budget_survives_restart_and_rotates(self):
        wallets=['a','b','c','d','e']
        self.raw.executescript("CREATE TABLE helius_sweep(wallet TEXT PRIMARY KEY); INSERT INTO helius_sweep VALUES('a'); INSERT INTO helius_sweep VALUES('b');")
        seen=set();backs=set()
        for hour in range(5):
            tasks=plan(self.raw,wallets,now=hour*3600)
            self.assertEqual(len(tasks),5)
            self.assertEqual(plan(self.raw,wallets,now=hour*3600+1),[])
            for lane,w in tasks:
                if lane=='backfill':backs.add(w);continue
                seen.add(w)
                self.raw.execute('INSERT OR REPLACE INTO recent_heads VALUES (?,?,?,?,?,?)',(w,'s',hour*3600,0,1,0))
            self.raw.commit()
        self.assertEqual(seen,set(wallets));self.assertEqual(backs,{'a','b'})

    def test_legacy_to_recent_migration_does_not_replay_existing_proofs(self):
        # Existing ledger uses raw cursor; the new queue gets its own baseline.
        self.paper.execute("DELETE FROM forward_meta WHERE key='recent_cursor'");self.paper.commit()
        self.poll([tx('a')]);self.poll([tx('b',1010),tx('a')])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        self.assertEqual(summary(self.paper)['simulated_fills'],0)

    def test_recent_exit_keeps_working_without_new_proofs(self):
        self.poll([tx('a')]);self.poll([tx('b',1010),tx('a')])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        cycle(self.raw,self.paper,lambda _:dict(bid=90,ask=90.1,at=1011),1011,
              recent_only=True,feed_ok=False)
        self.assertEqual(summary(self.paper)['open_positions'],0)
        self.assertEqual(summary(self.paper)['simulated_fills'],2)

    def test_startup_before_queue_exists_waits_and_still_checks_exits(self):
        self.poll([tx('a')]);self.poll([tx('b',1010),tx('a')])
        cycle(self.raw,self.paper,self.q,1010,recent_only=True)
        empty=sqlite3.connect(':memory:')
        try:
            cycle(empty,self.paper,lambda _:dict(bid=90,ask=90.1,at=1011),1011,recent_only=True)
            self.assertEqual(summary(self.paper)['open_positions'],0)
        finally:empty.close()
