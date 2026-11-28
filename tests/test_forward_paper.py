import json
import sqlite3
import unittest
from forward_paper import cycle,summary
from discovery import SOL,USDC

W='A'*32
T='B'*32


class ForwardTests(unittest.TestCase):
    def setUp(self):
        self.raw=sqlite3.connect(':memory:');self.paper=sqlite3.connect(':memory:')
        self.raw.execute('CREATE TABLE raw_helius(wallet TEXT,signature TEXT,observed REAL,payload TEXT)')
        self.q=lambda _:dict(bid=99.9,ask=100,at=1001,source='fixture')
        cycle(self.raw,self.paper,self.q,1000)

    def tearDown(self):
        self.raw.close();self.paper.close()

    def signal(self,sig='one',side='buy',at=1001,wallet=W):
        tx={'type':'SWAP','signature':sig,'feePayer':wallet,'timestamp':at,
            'tokenTransfers':[
             {'mint':SOL,'tokenAmount':1,'fromUserAccount':T if side=='buy' else wallet,
              'toUserAccount':wallet if side=='buy' else T},
             {'mint':USDC,'tokenAmount':100,'fromUserAccount':wallet if side=='buy' else T,
              'toUserAccount':T if side=='buy' else wallet}]}
        self.raw.execute('INSERT INTO raw_helius VALUES (?,?,?,?)',(wallet,sig,at,json.dumps(tx)))
        self.raw.commit()

    def test_buy_sell_and_costs(self):
        self.signal();self.assertEqual(cycle(self.raw,self.paper,self.q,1001)['fills_added'],1)
        self.assertAlmostEqual(summary(self.paper)['cash_usd'],950)
        self.signal('two','sell');cycle(self.raw,self.paper,self.q,1001)
        s=summary(self.paper)
        self.assertEqual(s['simulated_fills'],2)
        self.assertEqual(s['open_positions'],0)
        self.assertLess(s['equity_usd'],1000)

    def test_stale_no_replay_and_no_short(self):
        self.signal(at=500);self.signal('sell','sell')
        cycle(self.raw,self.paper,self.q,1001)
        self.assertEqual(summary(self.paper)['simulated_fills'],0)

    def test_restart_idempotency_and_one_position(self):
        self.signal();cycle(self.raw,self.paper,self.q,1001)
        self.signal('another');cycle(self.raw,self.paper,self.q,1001)
        cycle(self.raw,self.paper,self.q,1001)
        self.assertEqual(summary(self.paper)['simulated_fills'],1)

    def test_bad_quote_does_not_consume_signal(self):
        self.signal()
        with self.assertRaises(ValueError):
            cycle(self.raw,self.paper,lambda _:dict(bid=99,ask=100,at=900),1001)
        self.assertEqual(cycle(self.raw,self.paper,self.q,1001)['fills_added'],1)

    def test_feed_failure_blocks_entry_and_stop_still_exits(self):
        self.signal();cycle(self.raw,self.paper,self.q,1001,feed_ok=False)
        self.assertEqual(summary(self.paper)['simulated_fills'],0)
        self.signal('new');cycle(self.raw,self.paper,self.q,1001)
        cycle(self.raw,self.paper,lambda _:dict(bid=90,ask=90.1,at=1002),1002,feed_ok=False)
        self.assertEqual(summary(self.paper)['open_positions'],0)
        self.assertEqual(summary(self.paper)['simulated_fills'],2)

    def test_unrelated_wallet_sell_does_not_close(self):
        self.signal();cycle(self.raw,self.paper,self.q,1001)
        self.signal('unrelated','sell',wallet='C'*32);cycle(self.raw,self.paper,self.q,1001)
        self.assertEqual(summary(self.paper)['open_positions'],1)

    def test_activation_skips_existing_history(self):
        other=sqlite3.connect(':memory:');self.signal()
        cycle(self.raw,other,self.q,1001);cycle(self.raw,other,self.q,1001)
        self.assertEqual(summary(other)['simulated_fills'],0);other.close()
