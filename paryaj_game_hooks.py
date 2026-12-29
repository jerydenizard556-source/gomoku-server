"""WebSocket adapter for isolated Flash Paryaj testing."""
import asyncio
import os
import secrets
import time
from paryaj_game import Coordinator, TestWallet, ParyajError, settings, result_for_room

class Hooks:
    def __init__(self, game):
        self.game=game
        self.coordinator=None
        self.invites={}
        self.busy=set()
        self.allow=set(x.strip() for x in os.getenv('PARYAJ_TEST_PLAYER_IDS','').split(',') if x.strip())

    async def start(self):
        if os.getenv('GOMOKU_MODE','').lower()!='test' or os.getenv('PARYAJ_GAME_TEST_ENABLED')!='true' or len(self.allow)<2:
            return
        try:
            candidate=Coordinator(self.game['support_connection'],TestWallet(os.getenv('PARYAJ_WALLET_TEST_URL',''),os.getenv('PARYAJ_INTERNAL_SECRET','')))
            await asyncio.to_thread(candidate.init)
            await asyncio.to_thread(candidate.recover)
            self.coordinator=candidate
            asyncio.create_task(self.retry())
        except Exception:
            print('Paryaj test coordinator disabled (initialization failed).')

    async def retry(self):
        while self.coordinator:
            try:
                for mid in await asyncio.to_thread(self.coordinator.pending):
                    try: await asyncio.to_thread(self.coordinator.deliver,mid)
                    except Exception: pass
            except Exception: pass
            await asyncio.sleep(8)

    def eligible(self,ws):
        account=self.game['connected_accounts'].get(ws)
        return account if account and str(account.get('player_id')) in self.allow else None

    def occupied(self,pid):
        for room in self.game['rooms'].values():
            if any(p.get('player_id')==pid for p in room['players'].values()) and (not room.get('game_over') or not room.get('series_complete',True)):
                return True
        return False

    def wager_room(self,ws):
        acct=self.game['connected_accounts'].get(ws,{})
        pid=acct.get('player_id')
        if not pid: return False
        return any(room.get('paryaj_id') and not room.get('series_complete') and any(p.get('player_id')==pid for p in room['players'].values()) for room in self.game['rooms'].values())

    async def send(self,ws,kind,**data):
        await self.game['send'](ws,{'type':kind,**data})

    async def event(self,ws,data):
        kind=data['type']
        acct=self.eligible(ws)
        if kind=='paryaj_status':
            return await self.send(ws,'paryaj_status_result',enabled=bool(self.coordinator and acct),test_only=True)
        if not self.coordinator or not acct:
            return await self.send(ws,'paryaj_error',message='Paryaj sou sèvè tès izole a poko disponib pou kont sa a.')
        try:
            if not await asyncio.to_thread(self.game['support_age_confirmed_sync'],dict(acct)):
                raise ParyajError('Konfime ou gen 18 an oswa plis nan kont ou.')
            pid=acct['player_id']
            if kind=='paryaj_balance':
                answer=await asyncio.to_thread(self.coordinator.wallet,'balance',{'player_id':str(pid)})
                if answer.get('player_id')!=str(pid):raise ParyajError('Kont Wallet la pa koresponn.')
                return await self.send(ws,'paryaj_balance_result',balances=answer['balances'])
            if kind=='paryaj_withdraw_quote':
                answer=await asyncio.to_thread(self.coordinator.wallet,'withdraw_quote',{'player_id':str(pid),'network':data.get('network'),'amount':data.get('amount')})
                if answer.get('test_only') is not True:raise ParyajError('Sèvis retrè tès la pa disponib.')
                return await self.send(ws,'paryaj_withdraw_quote_result',quote=answer)
            if kind=='paryaj_withdraw_confirm':
                if data.get('accepted') is not True:raise ParyajError('Konfime frè ak montan retrè a.')
                answer=await asyncio.to_thread(self.coordinator.wallet,'withdraw_confirm',{'player_id':str(pid),'withdrawal_id':data.get('withdrawal_id')})
                if answer.get('test_only') is not True:raise ParyajError('Sèvis retrè tès la pa disponib.')
                return await self.send(ws,'paryaj_withdraw_confirm_result',withdrawal=answer)
            if kind=='paryaj_history':
                rows=await asyncio.to_thread(self.coordinator.history,pid)
                return await self.send(ws,'paryaj_history_result',records=rows)
            if kind=='paryaj_invite':
                if data.get('terms_accepted') is not True: raise ParyajError('Ou dwe aksepte kondisyon miz la.')
                terms=settings(data)
                target=data.get('target_player_id')
                if type(target) is not int or target==pid or str(target) not in self.allow:
                    raise ParyajError('Advèsè a pa kalifye pou tès la.')
                target_ws=next((client for client,a in reversed(list(self.game['connected_accounts'].items())) if a.get('player_id')==target),None)
                if not target_ws or self.occupied(pid) or self.occupied(target) or pid in self.busy or target in self.busy:
                    raise ParyajError('Youn nan jwè yo pa disponib.')
                now=time.monotonic()
                self.invites={k:v for k,v in self.invites.items() if now-v['created']<90}
                if any(x['p1']==pid or x['p2']==pid for x in self.invites.values()): raise ParyajError('Gen yon envitasyon deja an atant.')
                iid=secrets.token_urlsafe(24)
                self.invites[iid]={'p1':pid,'p2':target,'ws1':ws,'ws2':target_ws,'terms':terms,'created':now}
                await self.send(target_ws,'paryaj_invitation',invitation_id=iid,opponent=acct.get('username'),terms=terms)
                return await self.send(ws,'paryaj_notice',message='Envitasyon tès la voye; pa gen miz ki rezève ankò.')
            if kind=='paryaj_response':
                iid=str(data.get('invitation_id',''))
                inv=self.invites.get(iid)
                if not inv or inv['ws2'] is not ws or inv['p2']!=pid: raise ParyajError('Envitasyon pa valab.')
                if time.monotonic()-inv['created']>=90:
                    self.invites.pop(iid,None)
                    raise ParyajError('Envitasyon ekspire.')
                if data.get('accepted') is not True or data.get('terms_accepted') is not True:
                    self.invites.pop(iid,None)
                    await self.send(inv['ws1'],'paryaj_notice',message='Advèsè a refize envitasyon an.')
                    return await self.send(ws,'paryaj_notice',message='Envitasyon refize.')
                other=self.eligible(inv['ws1'])
                if not other or other.get('player_id')!=inv['p1']:
                    raise ParyajError('Advèsè a pa konekte ankò.')
                if not await asyncio.to_thread(self.game['support_age_confirmed_sync'],dict(other)):
                    raise ParyajError('Advèsè a dwe konfime li gen 18 an oswa plis.')
                if self.invites.get(iid) is not inv: raise ParyajError('Envitasyon deja trete.')
                self.invites.pop(iid,None)
                if any(self.occupied(n) or n in self.busy for n in (inv['p1'],pid)):
                    raise ParyajError('Youn nan jwè yo pa disponib.')
                self.busy.update((inv['p1'],pid))
                try:
                    await asyncio.to_thread(self.coordinator.reserve,iid,inv['p1'],pid,inv['terms'])
                    # After the network wait, check both authenticated sessions again.
                    a=self.eligible(inv['ws1']); b=self.eligible(ws)
                    if not a or not b or a['player_id']!=inv['p1'] or b['player_id']!=pid or any(self.occupied(n) for n in (inv['p1'],pid)):
                        await asyncio.to_thread(self.coordinator.queue_result,iid,'void',None)
                        raise ParyajError('Match la pa kòmanse. Ranbousman miz yo an atant.')
                    # No await between final availability check and attaching both players.
                    for participant in (inv['ws1'],ws):
                        self.game['remove_spec'](participant)
                        self.game['queue'][:]=[x for x in self.game['queue'] if x is not participant]
                        self.game['queued_match_settings'].pop(participant,None)
                    terms=inv['terms']; c=self.game['code'](); r=self.game['room_base'](terms['board_size'],terms['duration_minutes']*60,terms['series_limit'],terms['game_type'])
                    t1=self.game['session'](); t2=self.game['session']()
                    r['paryaj_id']=iid
                    r['players']={1:{'socket':inv['ws1'],'connected':True,'session_token':t1,'username':a['username'],'player_id':a['player_id']},2:{'socket':ws,'connected':True,'session_token':t2,'username':b['username'],'player_id':b['player_id']}}
                    self.game['rooms'][c]=r
                    event='mopyon_direct_match' if terms['game_type']=='mopyon' else 'direct_match'
                    for socket,number,token in ((inv['ws1'],1,t1),(ws,2,t2)):
                        await self.send(socket,event,room=c,player=number,session_token=token,message='Paryaj TÈS: miz yo rezève.',game_type=terms['game_type'],paryaj_id=iid)
                    await self.game['broadcast'](r)
                finally: self.busy.difference_update((inv['p1'],pid))
                return
            raise ParyajError('Aksyon paryaj pa valab.')
        except ParyajError as exc:
            await self.send(ws,'paryaj_error',message=str(exc))
        except Exception:
            await self.send(ws,'paryaj_error',message='Paryaj pa disponib kounye a; verifye istorik ou anvan yon lòt tantativ.')

    async def finish(self,room):
        if not self.coordinator or not room.get('paryaj_id') or room.get('_paryaj_queued'): return
        try:
            result=result_for_room(room)
            if result is None:return
            await asyncio.to_thread(self.coordinator.queue_result,room['paryaj_id'],*result)
            room['_paryaj_queued']=True
        except Exception:
            # Retry recording the authoritative room result; no client can override it.
            print('Paryaj result not yet persisted.')

    async def mark_review(self,room):
        if self.coordinator and room.get('paryaj_id') and not room.get('_paryaj_queued'):
            try:
                await asyncio.to_thread(self.coordinator.review,room['paryaj_id'],'held')
                room['_paryaj_queued']=True
            except Exception: print('Paryaj review not yet persisted.')
