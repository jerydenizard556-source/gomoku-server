"""Isolated game-server coordinator for Flash Paryaj.

Requires a separate test game DB and simulated Wallet. The game server, not the
browser, supplies terminal outcomes. Never automatically settle an unexplained
failure: preserve a durable review record and the participant locks.
"""
import json
import os
import re
import urllib.error
import urllib.request
from decimal import Decimal, InvalidOperation

CENT = Decimal('0.01')
WIN_BPS, DRAW_BPS = 1000, 500

class ParyajError(Exception):
    pass


def settings(data):
    currency = data.get('currency')
    raw = data.get('stake')
    if currency not in ('HTG','USD') or not isinstance(raw,str) or not re.fullmatch(r'[0-9]{1,8}(?:\.[0-9]{1,2})?',raw):
        raise ParyajError('Chwazi yon miz valab an HTG oswa USD.')
    amount = Decimal(raw)
    # Safety caps are for simulated test only, not production product choices.
    limit = Decimal('100') if currency == 'HTG' else Decimal('5')
    if not CENT <= amount <= limit:
        raise ParyajError(f'Miz tès la dwe ant 0.01 ak {limit} {currency}.')
    game = data.get('game_type')
    rounds = data.get('series_limit')
    duration = data.get('duration_minutes')
    size = data.get('board_size')
    if game not in ('gomoku','mopyon') or type(rounds) is not int or rounds not in (2,4,6,8,10) or type(duration) is not int or not 1 <= duration <= 30 or type(size) is not int or (game=='mopyon' and size!=3) or (game=='gomoku' and not 13<=size<=20):
        raise ParyajError('Paramèt seri match la pa valab.')
    return {'currency':currency,'stake':format(amount,'.2f'),'game_type':game,'series_limit':rounds,'duration_minutes':duration,'board_size':size,'win_bps':WIN_BPS,'draw_bps':DRAW_BPS}


def result_for_room(room):
    """Return authoritative series result; never settle an intermediate round."""
    if not room.get('paryaj_id') or not room.get('game_over') or not room.get('series_complete'):
        return None
    players = room['players']
    winner = room.get('series_winner')
    if winner in (1,2) and not room.get('draw'):
        return ('win', str(players[winner]['player_id']))
    if room.get('draw') and not winner and room.get('black_score') == room.get('red_score') and not room.get('abandonment'):
        return ('draw',None)
    raise ParyajError('Rezilta seri a pa valab; revizyon nesesè.')


SCHEMA = (
    '''CREATE TABLE IF NOT EXISTS flash_paryaj_matches (
        match_id VARCHAR(80) PRIMARY KEY, p1 INTEGER NOT NULL, p2 INTEGER NOT NULL,
        terms JSONB NOT NULL, status VARCHAR(24) NOT NULL,
        outcome VARCHAR(10), winner_id VARCHAR(100), commission NUMERIC(18,2),
        created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(), updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
        CHECK(p1<>p2), CHECK(status IN ('reserving','held','settle_pending','settled','refunded','rejected','review'))
    )''',
    '''CREATE TABLE IF NOT EXISTS flash_paryaj_player_locks (
        player_id INTEGER PRIMARY KEY, match_id VARCHAR(80) NOT NULL REFERENCES flash_paryaj_matches(match_id)
    )''',
)

class Coordinator:
    def __init__(self, connection, wallet_request):
        self.connection = connection
        self.wallet = wallet_request

    def init(self):
        with self.connection() as db, db.cursor() as c:
            for sql in SCHEMA: c.execute(sql)

    def recover(self):
        # A restart loses in-memory boards/handshakes. Do not presume the outcome.
        # Durable settle_pending records can still be delivered exactly once.
        # Only call at startup of a single isolated server instance.
        with self.connection() as db, db.cursor() as c:
            c.execute("UPDATE flash_paryaj_matches SET status='review',updated_at=NOW() WHERE status IN ('reserving','held')")

    def reserve(self, match_id, p1, p2, terms):
        if p1 == p2: raise ParyajError('Ou pa ka parye kont pwòp kont ou.')
        try:
            with self.connection() as db, db.cursor() as c:
                c.execute('INSERT INTO flash_paryaj_matches(match_id,p1,p2,terms,status) VALUES(%s,%s,%s,%s::jsonb,\'reserving\')',(match_id,p1,p2,json.dumps(terms)))
                for pid in sorted((p1,p2)):
                    c.execute('INSERT INTO flash_paryaj_player_locks(player_id,match_id) VALUES(%s,%s)',(pid,match_id))
        except Exception as exc:
            raise ParyajError('Gen yon paryaj aktif oswa yon pwoblèm bazdone.') from exc
        try:
            answer=self.wallet('hold',{'match_id':match_id,'player1_id':str(p1),'player2_id':str(p2),'currency':terms['currency'],'stake':terms['stake']})
            if answer.get('match_id')!=match_id or answer.get('status')!='held': raise ParyajError('Wallet pa konfime miz yo.')
        except DefinitiveRejection as exc:
            self.close(match_id,'rejected','reserving')
            raise ParyajError('Wallet pa gen ase balans oswa kont lan pa disponib.') from exc
        except Exception as exc:
            self.review(match_id,'reserving')
            raise ParyajError('Rezèvasyon an bezwen revizyon. Pa rekòmanse yon lòt paryaj.') from exc
        with self.connection() as db, db.cursor() as c:
            c.execute("UPDATE flash_paryaj_matches SET status='held',updated_at=NOW() WHERE match_id=%s AND status='reserving'",(match_id,))
            if c.rowcount!=1: raise ParyajError('Rezèvasyon an bezwen revizyon.')

    def review(self, match_id, expected):
        with self.connection() as db, db.cursor() as c:
            c.execute("UPDATE flash_paryaj_matches SET status='review',updated_at=NOW() WHERE match_id=%s AND status=%s",(match_id,expected))

    def close(self, match_id, status, expected, commission=None):
        with self.connection() as db, db.cursor() as c:
            c.execute('UPDATE flash_paryaj_matches SET status=%s,commission=%s,updated_at=NOW() WHERE match_id=%s AND status=%s',(status,commission,match_id,expected))
            if c.rowcount==1:
                c.execute('DELETE FROM flash_paryaj_player_locks WHERE match_id=%s',(match_id,))

    def queue_result(self, match_id, outcome, winner):
        # Persist immutable result BEFORE network delivery; retries reuse it.
        if outcome not in ('win','draw','void') or (outcome=='win') != bool(winner): raise ParyajError('Rezilta pa valab.')
        with self.connection() as db, db.cursor() as c:
            c.execute('SELECT p1,p2,status,outcome,winner_id FROM flash_paryaj_matches WHERE match_id=%s FOR UPDATE',(match_id,))
            row=c.fetchone()
            if not row or (winner and winner not in (str(row[0]),str(row[1]))): raise ParyajError('Rezilta pa valab.')
            if row[2] in ('settle_pending','settled','refunded') and (row[3],row[4]) == (outcome,winner): return
            if row[2]!='held': raise ParyajError('Rezilta an konfli; revizyon nesesè.')
            c.execute("UPDATE flash_paryaj_matches SET status='settle_pending',outcome=%s,winner_id=%s,updated_at=NOW() WHERE match_id=%s",(outcome,winner,match_id))

    def deliver(self, match_id):
        with self.connection() as db, db.cursor() as c:
            c.execute("SELECT outcome,winner_id FROM flash_paryaj_matches WHERE match_id=%s AND status='settle_pending'",(match_id,))
            row=c.fetchone()
        if not row: return
        answer=self.wallet('settle',{'match_id':match_id,'outcome':row[0],'winner_id':row[1]})
        expected='refunded' if row[0]=='void' else 'settled'
        if answer.get('match_id')!=match_id or answer.get('status')!=expected: raise ParyajError('Wallet pa konfime rezilta a.')
        try: fee=Decimal(answer['commission'])
        except (KeyError,InvalidOperation): raise ParyajError('Wallet pa konfime komisyon an.')
        if not fee.is_finite() or fee<0: raise ParyajError('Wallet pa konfime komisyon an.')
        self.close(match_id,expected,'settle_pending',fee)

    def pending(self):
        with self.connection() as db, db.cursor() as c:
            c.execute("SELECT match_id FROM flash_paryaj_matches WHERE status='settle_pending' ORDER BY updated_at LIMIT 50")
            return [row[0] for row in c.fetchall()]

    def history(self, player):
        with self.connection() as db, db.cursor() as c:
            c.execute('SELECT match_id,p1,p2,terms,status,outcome,winner_id,commission,created_at FROM flash_paryaj_matches WHERE p1=%s OR p2=%s ORDER BY created_at DESC LIMIT 100',(player,player))
            records=[]
            for match_id,p1,p2,terms,status,outcome,winner,fee,created in c.fetchall():
                records.append({'match_id':match_id,'opponent_id':p2 if p1==player else p1,'terms':terms,'status':status,'outcome':outcome,'winner_id':winner,'commission':str(fee) if fee is not None else None,'created_at':created.isoformat()})
            return records

class DefinitiveRejection(ParyajError): pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class TestWallet:
    def __init__(self, base, secret):
        # Prevent configuration of the production Wallet even by accident.
        if base.rstrip('/')!='https://flash-paryaj-wallet-staging.onrender.com' or len(secret)<32:
            raise ParyajError('Wallet tès izole pa konfigire.')
        self.base,self.secret=base.rstrip('/'),secret
    def __call__(self, action, payload):
        if action not in ('hold','settle','balance','withdraw_quote','withdraw_confirm'): raise ParyajError('Invalid wallet action')
        req=urllib.request.Request(self.base+'/internal/paryaj/'+action,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json','X-Paryaj-Secret':self.secret},method='POST')
        try:
            with urllib.request.build_opener(NoRedirect()).open(req,timeout=20) as response:
                return json.loads(response.read(8192))
        except urllib.error.HTTPError as exc:
            if action=='hold' and exc.code==409:
                try: detail=json.loads(exc.read(8192)).get('detail')
                except Exception: detail=None
                if detail in ('Insufficient balance','Wallet not found','Insufficient balance or invalid wallet amount'):
                    raise DefinitiveRejection(detail) from exc
            raise ParyajError('Wallet request failed; reconcile before retrying.') from exc
