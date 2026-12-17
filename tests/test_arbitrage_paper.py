import sqlite3
import unittest

from arbitrage_paper import cycle, summary


class ArbitragePaperTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(':memory:')
        self.now = 100000.0

    def quote_fn(self, coinbase=(100, 100), crypto=(100, 100), at=None):
        at = self.now if at is None else at
        return lambda _asset: {
            'coinbase': {'bid': coinbase[0], 'ask': coinbase[1], 'at': at, 'source': 'fixture'},
            'crypto_com': {'bid': crypto[0], 'ask': crypto[1], 'at': at, 'source': 'fixture'},
        }

    def test_no_edge_does_not_force_trade(self):
        result = cycle(self.db, self.quote_fn(), self.now)
        self.assertEqual(result['simulated_fills'], 0)
        self.assertEqual(result['closed_round_trips'], 0)
        self.assertEqual(result['last_decision'], 'no_net_edge')
        self.assertAlmostEqual(result['net_equity_change_usd'], 0, places=8)

    def test_two_legs_only_when_net_edge_survives_costs(self):
        cycle(self.db, self.quote_fn(), self.now)
        self.now += 60
        result = cycle(self.db, self.quote_fn(coinbase=(99.9, 100), crypto=(101.9, 102)), self.now)
        self.assertEqual(result['last_decision'], 'arb_signal')
        self.assertEqual(result['simulated_fills'], 2)
        self.assertEqual(result['closed_round_trips'], 1)
        self.assertGreater(result['fees_paid_usd'], 0)
        self.assertGreater(result['net_equity_change_usd'], 0)
        self.assertEqual(len(result['accounts']), 2)

    def test_inventory_is_a_real_blocker(self):
        cycle(self.db, self.quote_fn(), self.now)
        self.now += 60
        for _ in range(10):
            cycle(self.db, self.quote_fn(coinbase=(99.9, 100), crypto=(101.9, 102)), self.now)
            self.now += 31
        self.assertIn(summary(self.db)['last_decision'], ('inventory_or_cash_block', 'cooldown'))

    def test_stale_or_wide_quote_rejected(self):
        stale = cycle(self.db, self.quote_fn(at=self.now-31), self.now)
        self.assertEqual(stale['state'], 'waiting_for_valid_quotes')
        wide = cycle(self.db, self.quote_fn(coinbase=(90, 101)), self.now+1)
        self.assertEqual(wide['state'], 'waiting_for_valid_quotes')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM arb_quotes').fetchone()[0], 0)

    def test_restart_preserves_ledger(self):
        cycle(self.db, self.quote_fn(), self.now)
        self.now += 60
        cycle(self.db, self.quote_fn(coinbase=(99.9, 100), crypto=(101.9, 102)), self.now)
        before = summary(self.db)
        self.now += 31
        result = cycle(self.db, self.quote_fn(coinbase=(100, 100), crypto=(100, 100)), self.now)
        self.assertEqual(result['closed_round_trips'], before['closed_round_trips'])
        self.assertEqual(result['simulated_fills'], before['simulated_fills'])

