"""One-time authenticated WebSocket smoke test; isolated synthetic data only."""
import asyncio
import json
import os
from decimal import Decimal
from urllib.parse import urlparse

assert os.environ.get('PARYAJ_ISOLATED_STAGING') == 'true'
assert os.environ.get('GOMOKU_MODE') == 'test'
assert os.environ.get('PARYAJ_GAME_TEST_ENABLED') == 'true'
assert os.environ.get('PARYAJ_TEST_PLAYER_IDS') == '1,2'
assert urlparse(os.environ['DATABASE_URL']).path == '/flash_game_staging'
assert os.environ.get('PARYAJ_WALLET_TEST_URL') == 'https://flash-paryaj-wallet-staging.onrender.com'
password = os.environ['PARYAJ_STAGE_PLAYER_PASSWORD']
assert len(password) >= 32
import server
from websockets.asyncio.client import connect

def prepare():
    with server.support_connection() as db, db.cursor() as c:
        c.execute('SELECT current_database()')
        assert c.fetchone()[0]=='flash_game_staging'
        c.execute("CREATE TABLE IF NOT EXISTS flash_staging_checks(name TEXT PRIMARY KEY, status TEXT NOT NULL)")
        c.execute("SELECT status FROM flash_staging_checks WHERE name='websocket_v1'")
        row = c.fetchone()
        if row:
            assert row[0] == 'passed', 'Previous smoke check incomplete; review required'
            return False
        for pid, name in [(1,'flash_stage_one'), (2,'flash_stage_two')]:
            c.execute("INSERT INTO players(id,username,email,password_hash,adult_confirmed_at) VALUES(%s,%s,%s,%s,NOW()) ON CONFLICT(id) DO NOTHING", (pid,name,name+'@example.invalid',server.hash_password(password)))
        c.execute("SELECT setval(pg_get_serial_sequence('players','id'),GREATEST((SELECT MAX(id) FROM players),2),true)")
        c.execute("INSERT INTO flash_staging_checks VALUES('websocket_v1','running')")
    return True

async def send(ws, kind, **fields):
    await ws.send(json.dumps({'type':kind,**fields}))

async def receive(ws, kind, accept=lambda x: True, timeout=60):
    async with asyncio.timeout(timeout):
        while True:
            data=json.loads(await ws.recv())
            if data.get('type') in ('paryaj_error','error'):
                raise RuntimeError('Unexpected game message: '+str(data.get('message','error')))
            if data.get('type')==kind and accept(data):
                return data

async def request(ws, kind, **fields):
    await send(ws,kind,**fields)
    return await receive(ws,kind+'_result')

async def balances(ws):
    return {k:Decimal(v) for k,v in (await request(ws,'paryaj_balance'))['balances'].items()}

async def new_match(a,b):
    await send(a,'paryaj_invite',target_player_id=2,game_type='mopyon',series_limit=2,duration_minutes=5,board_size=3,currency='HTG',stake='10',terms_accepted=True)
    offer=await receive(b,'paryaj_invitation')
    await send(b,'paryaj_response',invitation_id=offer['invitation_id'],accepted=True,terms_accepted=True)
    match=await receive(a,'mopyon_direct_match')
    other=await receive(b,'mopyon_direct_match')
    assert match['room']==other['room'] and match['player']==1 and other['player']==2
    state=await receive(a,'state',lambda d: d.get('game_number')==1 and not d.get('game_over'))
    return match['room'],offer['invitation_id'],state

async def settled(ws,mid,outcome,fee):
    async with asyncio.timeout(90):
        while True:
            history=await request(ws,'paryaj_history')
            row=next(x for x in history['records'] if x['match_id']==mid)
            if row['status']=='settled':
                assert row['outcome']==outcome and Decimal(row['commission'])==fee
                return row
            assert row['status'] in ('held','settle_pending')
            await asyncio.sleep(1)

async def smoke():
    url='ws://127.0.0.1:'+str(server.PORT)
    async with connect(url) as a,connect(url) as b:
        for ws,name,pid in [(a,'flash_stage_one',1),(b,'flash_stage_two',2)]:
            user=await request(ws,'login',login=name,password=password)
            assert user['success'] and user['player_id']==pid
            assert (await request(ws,'paryaj_status'))['enabled']
        initial=[await balances(a),await balances(b)]
        room,mid,st=await new_match(a,b)
        for n in (1,2):
            if n==2:
                st=await receive(a,'state',lambda d:d['game_number']==2 and not d['game_over'])
            for r,c in [(0,0),(1,0),(0,1),(1,1),(0,2)]:
                player=st['turn']
                await send(a if player==1 else b,'move',room=room,row=r,col=c)
                st=await receive(a,'state',lambda d:d['game_number']==n and d['board'][r][c]==player)
        end=st if st['series_complete'] else await receive(a,'state',lambda d:d['game_number']==2 and d['series_complete'])
        assert end['draw'] and end['black_score']==end['red_score']==1
        await settled(a,mid,'draw',Decimal('1'))
        for i,ws in enumerate((a,b)):
            assert (await balances(ws))['HTG']==initial[i]['HTG']-Decimal('.50')
        print('FLASH_STAGING_WS_DRAW_OK',flush=True)
        room,mid,st=await new_match(a,b)
        await request(b,'leave_match',room=room)
        result=await receive(a,'state',lambda d:d['series_complete'] and d['abandonment'])
        assert result['series_winner']==1
        assert (await settled(a,mid,'win',Decimal('2')))['winner_id']=='1'
        assert (await balances(a))['HTG']==initial[0]['HTG']+Decimal('7.50')
        assert (await balances(b))['HTG']==initial[1]['HTG']-Decimal('10.50')
        print('FLASH_STAGING_WS_ABANDON_OK',flush=True)
        before=(await balances(a))['HTG']
        q=(await request(a,'paryaj_withdraw_quote',network='moncash',amount='25'))['quote']
        assert q['test_only'] and Decimal(q['total'])==Decimal('25.88')
        for i in range(2):
            w=(await request(a,'paryaj_withdraw_confirm',withdrawal_id=q['withdrawal_id'],accepted=True))['withdrawal']
            assert w['status']=='completed' and w['test_only']
        assert (await balances(a))['HTG']==before-Decimal('25.88')
        print('FLASH_STAGING_WS_WITHDRAW_OK',flush=True)

async def run():
    check=prepare()
    task=asyncio.create_task(server.main())
    try:
        for i in range(120):
            if task.done(): await task
            if server.paryaj_hooks.coordinator:
                try:
                    async with connect('ws://127.0.0.1:'+str(server.PORT),open_timeout=2): pass
                    break
                except OSError: pass
            await asyncio.sleep(.5)
        else: raise RuntimeError('Staging game server did not initialize')
        if check:
            await smoke()
            with server.support_connection() as db, db.cursor() as c:
                c.execute("UPDATE flash_staging_checks SET status='passed' WHERE name='websocket_v1'")
        print('FLASH_STAGING_GAME_WS_OK',flush=True)
        await task
    finally:
        task.cancel()

if __name__=='__main__': asyncio.run(run())
