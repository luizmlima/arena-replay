from datetime import UTC, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from uuid import uuid4, UUID

import pytest
from fastapi.testclient import TestClient
from backend.main import create_app
from backend.orders import OrderStore, expire_pending
from backend.pix_sandbox import (PixService, PixError, verified, MARKER, MARKER_TEXT,
                                MercadoPagoSandbox)
from recorder.storage_manager import protected
from recorder.catalog import Segment


def payload(reference, approved=False):
    status, detail = ('processed','accredited') if approved else ('action_required','waiting_transfer')
    return {'id':'ORDTSTabc', 'type':'online','country_code':'BRA','external_reference':reference,
            'total_amount':'50.00','status':status,'status_detail':detail,
            'transactions':{'payments':[{'id':'PAYabc','amount':'50.00','status':status,'status_detail':detail,
                'payment_method':{'id':'pix','type':'bank_transfer','qr_code':'000201',
                    'ticket_url':'https://www.mercadopago.com.br/sandbox/payments/test/ticket'}}]}}


class Provider:
    def __init__(self):
        self.calls = 0
        self.ref = None
    def create(self, identifier, cents):
        assert cents == 5000
        self.calls += 1
        self.ref = identifier
        return payload(identifier)
    def get(self, provider_id):
        assert provider_id == 'ORDTSTabc'
        return payload(self.ref, True)


@pytest.fixture
def setup(tmp_path):
    storage = tmp_path/'.arena-pix-test-unit'
    storage.mkdir(mode=0o700)
    (storage/MARKER).write_text(MARKER_TEXT)
    store = OrderStore(storage/'database'/'orders.sqlite3')
    now = datetime.now(UTC)
    # Avoid a nondeterministic test near the daily cutoff.
    created = now.replace(hour=12,minute=0,second=0,microsecond=0)
    start = now-timedelta(days=1)
    token = uuid4()
    order = store.create(token, {'court':'court01','mode':'replay','delivery':'combined','ranges':[{'start':start.isoformat(),'end':(start+timedelta(minutes=10)).isoformat()}]}, {'price_cents':5000,'currency':'BRL','duration_seconds':600})
    # Unit test clock/cutoff independent of actual wall time.
    with store.connection() as db:
        db.execute('UPDATE orders SET created_at=?',(created.isoformat(),))
    return storage, store, token, UUID(order['id'])


@pytest.fixture(autouse=True)
def cutoff(monkeypatch):
    import backend.pix_sandbox as pix
    monkeypatch.setattr(pix,'payment_deadline',lambda _:datetime.now(UTC)+timedelta(hours=1))


def test_payment_intent_is_atomic_and_duplicate_safe(setup):
    storage,store,token,oid=setup
    provider=Provider(); service=PixService(store,provider)
    with ThreadPoolExecutor(max_workers=4) as pool:
        result=list(pool.map(lambda _:service.start(oid,token),range(4)))
    assert all(o is not None for o in result)
    assert provider.calls == 1
    assert service.public(str(oid))['qr_code']=='000201'
    assert store.claim() is None
    assert service.start(oid,uuid4()) is None
    service.reconcile()
    assert store.get(oid,token)['status']=='paid'
    assert store.claim()['id']==str(oid)
    service.reconcile()
    assert store.get(oid,token)['status']=='processing'


def test_unresolved_payment_survives_cutoff_and_simulation(setup):
    storage,store,token,oid=setup
    provider=Provider(); service=PixService(store,provider)
    service.start(oid,token)
    future=datetime.now(UTC)+timedelta(days=2)
    with store.connection() as db:
        assert expire_pending(db,future)==0
        row=db.execute('SELECT * FROM orders').fetchone()
        assert store.public(row,now=future)['status']=='pending_payment'
    assert protected(storage,future)['court01']
    assert store.mark_test_paid(oid,token)['status']=='pending_payment'
    service.reconcile()
    assert store.get(oid,token)['status']=='paid'


def test_ambiguous_post_never_creates_second_charge(setup):
    _,store,token,oid=setup
    class Broken(Provider):
        def create(self,*a):
            self.calls+=1
            raise PixError('timeout')
    provider=Broken(); service=PixService(store,provider)
    with pytest.raises(PixError): service.start(oid,token)
    assert service.public(str(oid))['state']=='review'
    assert service.start(oid,token)['status']=='pending_payment'
    assert provider.calls==1
    assert store.claim() is None


@pytest.mark.parametrize('mutate',[
    lambda d:d.update(id='ORDprod'), lambda d:d.update(external_reference='other'),
    lambda d:d.update(total_amount='49.99'),lambda d:d.update(country_code='USA'),
    lambda d:d.update(live_mode=True),lambda d:d.update(currency_id='USD'),
    lambda d:d['transactions']['payments'][0].update(amount='0.01'),
    lambda d:d['transactions']['payments'][0].update(id='PAYwrong'),
    lambda d:d['transactions']['payments'][0]['payment_method'].update(id='visa'),
    lambda d:d['transactions']['payments'][0]['payment_method'].update(ticket_url='https://evil.example/sandbox/'),
    lambda d:d['transactions']['payments'].append(deepcopy(d['transactions']['payments'][0])),
])
def test_rejects_mismatched_provider_approval(mutate):
    data=payload('ref',True); mutate(data)
    with pytest.raises(PixError): verified(data,'ref',5000,'ORDTSTabc','PAYabc')


def test_approved_requires_all_status_fields():
    data=payload('ref',True);data['transactions']['payments'][0]['status_detail']='waiting_transfer'
    assert verified(data,'ref',5000)[2]=='review'


def test_sandbox_mode_is_opt_in_and_isolated(tmp_path, setup):
    storage,_,_,_=setup
    with pytest.raises(RuntimeError): create_app(tmp_path,pix_provider=Provider())
    with pytest.raises(RuntimeError): create_app(storage,pix_provider=Provider(),public_mode=True)
    with pytest.raises(RuntimeError): create_app(storage,pix_provider=Provider(),test_payments=True)
    with pytest.raises(RuntimeError): create_app(storage)
    with TestClient(create_app(tmp_path,test_payments=False)) as client:
        assert client.get('/api/checkout/config').json()=={'test_payments':False}
        assert client.post('/api/orders/'+str(uuid4())+'/pix',headers={'X-Order-Token':str(uuid4())}).status_code==404


def test_http_checkout_uses_server_price_and_provider_confirmation(setup, monkeypatch):
    storage,store,token,oid=setup
    provider=Provider()
    # Worker is deliberately disabled for deterministic state assertions here.
    monkeypatch.setattr('backend.main.worker',lambda storage,store,stop:stop.wait())
    monkeypatch.setattr('backend.pix_sandbox.PixService.loop',lambda self,storage,stop:stop.wait())
    headers={'X-Order-Token':str(token)}
    path='/api/orders/'+str(oid)
    with TestClient(create_app(storage,test_payments=False,public_mode=False,pix_provider=provider)) as client:
        assert client.get('/api/checkout/config').json()['pix_sandbox']
        assert client.post(path+'/pix',headers={'X-Order-Token':str(uuid4())}).status_code==404
        assert client.post(path+'/simulate-payment',headers=headers).status_code==404
        assert client.post(path+'/pix',headers=headers).json()['pix']['state']=='pending'
        assert client.get(path+'/files',headers=headers).status_code!=200
        assert client.post(path+'/pix',headers=headers).status_code==200
        PixService(store,provider).reconcile()
        assert client.get(path,headers=headers).json()['status']=='paid'
        assert provider.calls==1


def test_nonfixture_amount_rejected_without_network(setup):
    _,store,token,oid=setup
    with store.connection() as db: db.execute('UPDATE orders SET price_cents=500')
    provider=Provider(); service=PixService(store,provider)
    with pytest.raises(PixError): service.start(oid,token)
    assert provider.calls==0


def test_provider_posts_stable_key_and_server_amount(monkeypatch):
    p=MercadoPagoSandbox('APP_USR'+'x'*20)
    recorded=[]
    monkeypatch.setattr(p,'_request',lambda *args:recorded.append(args))
    ref=str(uuid4()); p.create(ref,5000)
    path,body,key=recorded[0]
    assert path=='/v1/orders' and key==ref and body['external_reference']==ref
    assert body['total_amount']==body['transactions']['payments'][0]['amount']=='50.00'
    with pytest.raises(PixError): p.create(ref,500)


def test_even_approved_post_requires_independent_get(setup):
    _,store,token,oid=setup
    class Immediate(Provider):
        def create(self, identifier, cents):
            self.ref=identifier
            return payload(identifier,True)
    service=PixService(store,Immediate())
    service.start(oid,token)
    assert store.get(oid,token)['status']=='pending_payment'
    assert store.claim() is None
    service.reconcile()
    assert store.get(oid,token)['status']=='paid'


def test_interrupted_intent_and_known_provider_recovery(setup):
    _,store,token,oid=setup
    provider=Provider(); service=PixService(store,provider)
    service.start(oid,token)
    restarted=PixService(store,provider)
    restarted.recover()
    restarted.reconcile()
    assert store.get(oid,token)['status']=='paid'
    assert provider.calls==1
