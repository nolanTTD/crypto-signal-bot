import sqlite3
import tempfile
import unittest
from pathlib import Path
from market_paper import cycle, summary, FEE, SLIPPAGE


class MarketPaperTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.start = 60000

    def tearDown(self):
        self.db.close()

    def tick(self, minute, price=100, db=None, **quote):
        now = self.start+minute*60
        q = dict(bid=price,ask=price,at=now,source='fixture')
        q.update(quote)
        return cycle(self.db if db is None else db,lambda _:q,now)

    def warm(self):
        for i in range(30):
            self.tick(i)

    def accounts(self):
        return {r['strategy']:r for r in summary(self.db)['strategies']}

    def test_forward_warmup_no_forced_trades(self):
        self.warm()
        self.assertEqual(self.tick(30)['continuous_samples'],31)
        for r in self.accounts().values():
            self.assertEqual(r['simulated_fills'],0)
            self.assertEqual(r['equity_usd'],1000)
            self.assertEqual(r['last_decision'],'no_entry_signal')

    def test_breakout_costs_idempotency_and_one_position(self):
        self.warm()
        result = self.tick(30,101)
        self.assertEqual(result['fills_added'],1)
        r = self.accounts()['momentum_v1']
        self.assertEqual(r['cash_usd'],950)
        self.assertLess(r['equity_usd'],1000)
        self.assertGreater(r['fees_paid_usd'],0)
        self.assertEqual(self.tick(30,102)['fills_added'],0)
        self.tick(31,102)
        self.assertEqual(self.accounts()['momentum_v1']['simulated_fills'],1)

    def test_dip_requires_recovery_not_just_falling(self):
        self.warm()
        self.tick(30,98)
        self.assertEqual(self.accounts()['dip_recovery_v1']['simulated_fills'],0)
        self.tick(31,98.4)
        a = self.accounts()
        self.assertEqual(a['dip_recovery_v1']['simulated_fills'],1)
        self.assertEqual(a['momentum_v1']['simulated_fills'],0)

    def test_gap_resets_entry_warmup(self):
        self.warm()
        r = self.tick(40,105)
        self.assertEqual(r['continuous_samples'],1)
        self.assertEqual(r['fills_added'],0)
        self.assertEqual(self.accounts()['momentum_v1']['last_decision'],'warming_up_after_gap')

    def test_stale_wide_future_invalid_quotes_never_persist(self):
        for q in ({'at':self.start-31},{'bid':100,'ask':110},
                  {'at':self.start+1},{'ask':float('nan')}):
            with self.assertRaises(ValueError):
                self.tick(0,**q)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM market_quotes').fetchone()[0],0)

    def test_duplicate_quote_at_new_minute_does_not_trade(self):
        # A still-valid timestamp must also advance, even across bucket boundary.
        q = lambda _:dict(bid=100,ask=100,at=self.start+59)
        cycle(self.db,q,self.start+59)
        r = cycle(self.db,q,self.start+61)
        self.assertEqual(r['state'],'waiting_for_next_quote')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM market_quotes').fetchone()[0],1)

    def test_stop_after_feed_gap_and_no_same_tick_reentry(self):
        self.warm(); self.tick(30,101)
        r = self.tick(90,90)
        a = self.accounts()['momentum_v1']
        self.assertEqual(a['simulated_fills'],2)
        self.assertEqual(a['open_positions'],0)
        self.assertEqual(a['last_decision'],'stop_loss')
        self.assertLess(a['realized_pnl_usd'],0)
        self.assertAlmostEqual(a['equity_usd']-1000,a['realized_pnl_usd'])
        self.assertGreater(a['max_drawdown_pct'],0)

    def test_take_profit_fee_math_and_closed_round_trip(self):
        self.warm(); self.tick(30,101); self.tick(31,111)
        a = self.accounts()['momentum_v1']
        expected = 950+50/(101*(1+SLIPPAGE)*(1+FEE))*111*(1-SLIPPAGE)*(1-FEE)
        self.assertAlmostEqual(a['equity_usd'],expected)
        self.assertEqual(a['closed_round_trips'],1)
        self.assertEqual(a['last_decision'],'take_profit')
        self.tick(32,112)
        self.assertEqual(self.accounts()['momentum_v1']['last_decision'],'cooldown')
        self.assertEqual(self.accounts()['momentum_v1']['simulated_fills'],2)

    def test_max_hold_and_loss_limit(self):
        self.warm(); self.tick(30,101); self.tick(1470,101)
        self.assertEqual(self.accounts()['momentum_v1']['last_decision'],'max_hold')
        self.db.execute("UPDATE market_accounts SET cash=949 WHERE strategy='momentum_v1'")
        self.db.commit()
        self.tick(1471,102)
        self.assertEqual(self.accounts()['momentum_v1']['last_decision'],'equity_loss_limit')

    def test_disk_restart_keeps_cash_position_and_activation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'paper.sqlite3'
            with sqlite3.connect(path) as db:
                for i in range(30): self.tick(i,db=db)
                self.tick(30,101,db=db)
                activated = summary(db)['activated']
            with sqlite3.connect(path) as db:
                self.assertEqual(self.tick(30,101,db=db)['fills_added'],0)
                self.tick(31,102,db=db)
                a = {a['strategy']:a for a in summary(db)['strategies']}['momentum_v1']
                self.assertEqual(a['simulated_fills'],1)
                self.assertEqual(a['open_positions'],1)
                self.assertEqual(a['cash_usd'],950)
                self.assertEqual(summary(db)['activated'],activated)

    def test_equity_mark_and_benchmark_include_exit_costs(self):
        r = self.tick(0)
        self.assertLess(r['buy_hold_liquidation_equity_usd'],1000)
        self.assertEqual(r['cash_benchmark_usd'],1000)
        self.assertEqual(len(r['strategies']),2)
        self.assertFalse(r['live_execution'])
