import json
import sqlite3
import unittest
from datetime import datetime, timezone
from decimal import Decimal
from paryaj_game import Coordinator, ParyajError, DefinitiveRejection, settings, result_for_room

class Cursor:
    def __init__(self,db):self.c=db.cursor()
    def __enter__(self):return self
    def __exit__(self,*args):self.c.close()
    def execute(self,sql,args=()):
        sql=sql.replace('%s::jsonb','%s').replace('%s','?').replace(' FOR UPDATE','').replace('DEFAULT NOW()','DEFAULT (NOW())')
        self.c.execute(sql,tuple(str(a) if isinstance(a,Decimal) else a for a in args))
    @property
    def rowcount(self):return self.c.rowcount
    def fetchone(self):return self.c.fetchone()
    def fetchall(self):return self.c.fetchall()
class Connection:
    def __init__(self,db):self.db=db
    def __enter__(self):self.db.__enter__();return self
    def __exit__(self,*a):return self.db.__exit__(*a)
    def cursor(self):return Cursor(self.db)

class Tests(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.db.create_function('NOW',0,lambda:'2026-12-28T00:00:00Z')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.log=[];self.fail=False;self.reject=False
        self.coordinator=Coordinator(lambda:Connection(self.db),self.wallet)
        self.coordinator.init()
        self.terms=settings(dict(currency='USD',stake='5',game_type='gomoku',series_limit=10,duration_minutes=5,board_size=15))
        self.mid='unique_test_match_1'
    def wallet(self,action,data):
        self.log.append((action,data.copy()))
        if self.reject:raise DefinitiveRejection('Insufficient balance')
        if self.fail:raise TimeoutError()
        if action=='hold':return {'match_id':data['match_id'],'status':'held'}
        return {'match_id':data['match_id'],'status':'refunded' if data['outcome']=='void' else 'settled','commission':'0.50'}
    def status(self):return self.db.execute('SELECT status FROM flash_paryaj_matches WHERE match_id=?',(self.mid,)).fetchone()[0]
    def test_hold_two_players_then_result_delivery_retry(self):
        self.coordinator.reserve(self.mid,1,2,self.terms)
        self.assertEqual(self.status(),'held')
        with self.assertRaises(ParyajError):self.coordinator.reserve('another_test_match',2,3,self.terms)
        with self.assertRaises(ParyajError):self.coordinator.queue_result(self.mid,'win','3')
        self.coordinator.queue_result(self.mid,'draw',None)
        self.assertEqual(self.status(),'settle_pending')
        with self.assertRaises(ParyajError):self.coordinator.queue_result(self.mid,'win','1')
        self.fail=True
        with self.assertRaises(TimeoutError):self.coordinator.deliver(self.mid)
        self.assertEqual(self.coordinator.pending(),[self.mid])
        self.fail=False;self.coordinator.deliver(self.mid)
        self.assertEqual(self.status(),'settled')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM flash_paryaj_player_locks').fetchone()[0],0)
        self.coordinator.queue_result(self.mid,'draw',None)
        self.coordinator.deliver(self.mid)
        self.assertEqual(len(self.log),3)
    def test_ambiguous_reservation_requires_review(self):
        self.fail=True
        with self.assertRaises(ParyajError):self.coordinator.reserve(self.mid,1,2,self.terms)
        self.assertEqual(self.status(),'review')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM flash_paryaj_player_locks').fetchone()[0],2)
    def test_definite_insufficient_funds_releases_locks(self):
        self.reject=True
        with self.assertRaises(ParyajError):self.coordinator.reserve(self.mid,1,2,self.terms)
        self.assertEqual(self.status(),'rejected')
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM flash_paryaj_player_locks').fetchone()[0],0)
    def test_restart_preserves_queued_result_and_reviews_unfinished(self):
        self.coordinator.reserve(self.mid,1,2,self.terms)
        self.coordinator.reserve('other_test_match',3,4,self.terms)
        self.coordinator.queue_result('other_test_match','win','3')
        self.coordinator.recover()
        self.assertEqual(self.status(),'review')
        self.assertEqual(self.coordinator.pending(),['other_test_match'])
    def test_result_only_on_verified_final_round(self):
        r={'paryaj_id':self.mid,'game_over':True,'series_complete':False,'players':{1:{'player_id':1},2:{'player_id':2}},'black_score':2,'red_score':2,'series_winner':None,'draw':True}
        self.assertIsNone(result_for_room(r))
        r['series_complete']=True
        self.assertEqual(result_for_room(r),('draw',None))
        r.update(series_winner=2,draw=False)
        self.assertEqual(result_for_room(r),('win','2'))
        r.update(series_winner=None,draw=False,abandonment=True)
        with self.assertRaises(ParyajError):result_for_room(r)
    def test_malformed_terms_and_test_limits(self):
        for val in ('NaN','5.01','0','0.001','-1',5):
            with self.assertRaises(ParyajError):settings(dict(self.terms,stake=val))
        self.assertEqual(self.terms['win_bps'],1000)
        self.assertEqual(self.terms['draw_bps'],500)
if __name__=='__main__':unittest.main()
