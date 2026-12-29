"""Cross-repository local test, using the actual game and wallet ledger logic.
SQLite substitutes for the PostgreSQL schema; no external funds or network.
"""
import unittest
import sqlite3
from decimal import Decimal
from paryaj_game import Coordinator, settings
from test_paryaj_game import Connection
try:
    from paryaj_ledger import ParyajLedger
    from test_paryaj_ledger import Session
except ImportError as exc:
    raise unittest.SkipTest('Add the Wallet feature checkout to PYTHONPATH to run cross-repository tests') from exc

class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.game_db=sqlite3.connect(':memory:')
        self.game_db.create_function('NOW',0,lambda:'2026-12-28T00:00:00Z')
        self.game_db.execute('PRAGMA foreign_keys=ON')
        self.wallet_db=Session()
        self.wallet_db.db.execute("INSERT INTO wallet_accounts VALUES ('1','HTG',100,20,100,'2026-12-28')")
        self.wallet_db.db.execute("INSERT INTO wallet_accounts VALUES ('2','HTG',100,20,100,'2026-12-28')")
        self.wallet_db.db.commit()
        self.ledger=ParyajLedger(self.wallet_db,lambda s:s)
        self.lose_reply=False
        self.coordinator=Coordinator(lambda:Connection(self.game_db),self.wallet_request)
        self.coordinator.init()
    def wallet_request(self,action,data):
        if action=='hold':
            return self.wallet_db.transaction(lambda:self.ledger.hold(data['match_id'],data['player1_id'],data['player2_id'],data['currency'],data['stake'],1000,500))
        if action=='settle':
            answer=self.wallet_db.transaction(lambda:self.ledger.settle(data['match_id'],data['outcome'],data['winner_id']))
            if self.lose_reply:self.lose_reply=False;raise TimeoutError('simulated lost acknowledgement after commit')
            return answer
        raise AssertionError(action)
    def terms(self,stake,currency):return settings(dict(stake=stake,currency=currency,game_type='gomoku',duration_minutes=5,series_limit=10,board_size=15))
    def test_draw_across_both_ledgers_with_lost_ack(self):
        mid='e2e_test_draw_001'
        self.coordinator.reserve(mid,1,2,self.terms('100','HTG'))
        self.assertEqual(self.wallet_db.balance('1'),0)
        self.assertEqual(self.wallet_db.balance('2'),0)
        self.coordinator.queue_result(mid,'draw',None)
        self.lose_reply=True
        with self.assertRaises(TimeoutError):self.coordinator.deliver(mid)
        self.assertEqual(self.coordinator.pending(),[mid])
        self.coordinator.deliver(mid)
        self.assertEqual(self.wallet_db.balance('1'),95)
        self.assertEqual(self.wallet_db.balance('2'),95)
        self.assertEqual(self.wallet_db.balance('admin'),10)
        self.assertEqual(self.wallet_db.events(),5)
        self.assertEqual(self.coordinator.pending(),[])
    def test_usd_win_same_currency(self):
        mid='e2e_test_win_0001'
        self.coordinator.reserve(mid,1,2,self.terms('5','USD'))
        self.coordinator.queue_result(mid,'win','1');self.coordinator.deliver(mid)
        self.assertEqual(self.wallet_db.balance('1','balance_usd'),24)
        self.assertEqual(self.wallet_db.balance('2','balance_usd'),15)
        self.assertEqual(self.wallet_db.balance('admin','balance_usd'),1)
        self.assertEqual(self.wallet_db.balance('1'),100)
if __name__=='__main__':unittest.main()
