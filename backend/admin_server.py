"""Private admin service. Bind only to loopback; never publish via public proxy."""
from datetime import date, datetime, timedelta, UTC
from pathlib import Path
from threading import Lock
from uuid import UUID
import hmac
import logging
import secrets
import time
import json

from fastapi import FastAPI, HTTPException, Request, Query
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware
from backend.admin import ASSETS, SECURITY, STATUSES, snapshot, register_order_status, PAID_CENTS_SQL
from backend.admin_auth import load_credentials, verify
from backend.orders import OrderStore
from backend.public_security import PublicGuard, safe_validation_error
from recorder.continuous import ARENA_ZONE
from recorder.settings import Settings, load_settings, save_settings
from recorder.storage_lock import storage_lock, StorageBusy

LOG=logging.getLogger(__name__)
COOKIE='arena_admin_session'
TTL=30*60

class Login(BaseModel):
    model_config=ConfigDict(extra='forbid')
    password: str=Field(max_length=128)

class OperationalSettings(BaseModel):
    model_config=ConfigDict(extra='forbid')
    start: str
    end: str
    maintenance: str


def create_admin_app(storage=Path('storage'), *, testing=False):
    storage=Path(storage).resolve()
    app=FastAPI(title='Arena Replay Admin',docs_url=None,redoc_url=None,openapi_url=None)
    app.add_exception_handler(RequestValidationError, safe_validation_error)
    app.add_middleware(TrustedHostMiddleware,allowed_hosts=['127.0.0.1','localhost']+(['testserver'] if testing else []))
    origins={'http://127.0.0.1:8001','http://localhost:8001'} | ({'http://testserver'} if testing else set())
    state_lock=Lock(); store_lock=Lock(); sessions={}; failures=[]; store=None
    def get_store():
        nonlocal store
        with store_lock:
            if store is None:
                store=OrderStore(storage/'database'/'orders.sqlite3')
            return store
    def response(data, **kwargs):
        return JSONResponse(data,headers=SECURITY,**kwargs)
    @app.middleware('http')
    async def boundary(request, call_next):
        if not testing and (request.client is None or request.client.host not in ('127.0.0.1','::1')):
            return response({'detail':'Private admin only'},status_code=403)
        if request.method not in ('GET','HEAD','OPTIONS') and request.headers.get('origin') not in origins:
            return response({'detail':'Invalid origin'},status_code=403)
        try:
            if request.url.path.startswith('/api/admin/'):
                with storage_lock(storage):
                    result=await call_next(request)
            else:
                result=await call_next(request)
        except StorageBusy:
            return response({'detail':'Manutenção em andamento. Tente novamente.'},status_code=503)
        for key,value in SECURITY.items():
            result.headers[key]=value
        return result
    def auth(request):
        token=request.cookies.get(COOKIE,'')
        with state_lock:
            expiry=sessions.get(token,0)
            if expiry <= time.monotonic():
                sessions.pop(token,None)
                raise HTTPException(401,'Sessão expirada. Entre novamente.')
        return token
    @app.get('/admin')
    def page():
        return FileResponse(ASSETS/'index.html',media_type='text/html')
    @app.get('/admin/app.js')
    def script():
        return FileResponse(ASSETS/'app.js',media_type='text/javascript')
    @app.get('/admin/style.css')
    def style():
        return FileResponse(ASSETS/'style.css',media_type='text/css')
    @app.post('/api/admin/login')
    def login(body: Login):
        credentials=load_credentials(storage)
        if not credentials:
            raise HTTPException(503,'Configure as credenciais no terminal.')
        if credentials.get('mode') != 'password' or 'totp' in credentials:
            raise HTTPException(503,'Credenciais antigas. Configure novamente pelo terminal.')
        with state_lock:
            now=time.monotonic()
            failures[:]=[t for t in failures if now-t<300]
            if len(failures)>=5:
                raise HTTPException(429,'Muitas tentativas. Aguarde cinco minutos.',headers={'Retry-After':'300'})
            if not verify(credentials,body.password):
                failures.append(now); LOG.warning('Administrative login rejected')
                raise HTTPException(401,'Senha inválida.')
            failures.clear()
            sessions.clear()  # one administrator session; new login invalidates old one
            token=secrets.token_urlsafe(32); sessions[token]=now+TTL
        LOG.info('Administrative login accepted')
        result=response({'authenticated':True})
        result.set_cookie(COOKIE,token,max_age=TTL,httponly=True,samesite='strict',path='/api/admin')
        return result
    @app.post('/api/admin/logout')
    def logout(request: Request):
        with state_lock:
            sessions.pop(request.cookies.get(COOKIE,''),None)
        result=response({'authenticated':False}); result.delete_cookie(COOKIE,path='/api/admin',httponly=True,samesite='strict'); return result
    @app.get('/api/admin/overview')
    def overview(request: Request):
        auth(request); return response(snapshot(storage,get_store(),30))
    @app.put('/api/admin/settings')
    def update(request: Request, body: OperationalSettings):
        auth(request)
        try:
            settings=Settings(**body.model_dump()); save_settings(storage,settings)
        except ValueError as exc:
            raise HTTPException(422,str(exc)) from None
        LOG.info('Administrative operational settings updated')
        return response(settings.payload())
    @app.get('/api/admin/orders')
    def orders(request: Request, start: date|None=None, end: date|None=None, status: str|None=None,
               court: str|None=None, page: int=Query(1,ge=1,le=100000)):
        auth(request)
        if (status and status not in STATUSES) or (court and court not in ('court01','court02','court03','court04')) or (start and end and start>end):
            raise HTTPException(422,'Filtros inválidos.')
        if end==date.max:
            raise HTTPException(422,'Data final inválida.')
        filters=[]; args=[]
        if start:
            filters.append('created_at >= ?');args.append(datetime.combine(start,datetime.min.time(),ARENA_ZONE).astimezone(UTC).isoformat())
        if end:
            filters.append('created_at < ?');args.append(datetime.combine(end+timedelta(days=1),datetime.min.time(),ARENA_ZONE).astimezone(UTC).isoformat())
        if status: filters.append('effective_status(status, ready_at, created_at) = ?');args.append(status)
        if court: filters.append("json_extract(selection, '$.court') = ?");args.append(court)
        where=' WHERE '+' AND '.join(filters) if filters else ''
        now = datetime.now(UTC)
        with get_store().connection() as db:
            db.execute('BEGIN')
            register_order_status(db, now)
            summary=db.execute(f"SELECT COUNT(*) n, COALESCE(SUM({PAID_CENTS_SQL}),0) paid FROM orders"+where,args).fetchone()
            rows=db.execute('SELECT * FROM orders'+where+' ORDER BY created_at DESC,id DESC LIMIT 20 OFFSET ?',args+[(page-1)*20]).fetchall()
        data=[{k:v for k,v in OrderStore.public(row, now=now).items() if k!='ranges'} for row in rows]
        return response({'orders':data,'total':summary['n'],'simulated_paid_cents':summary['paid'],'page':page,'page_size':20})
    @app.get('/api/admin/orders/{identifier}')
    def detail(request: Request,identifier: UUID):
        auth(request)
        with get_store().connection() as db:
            row=db.execute('SELECT * FROM orders WHERE id=?',(str(identifier),)).fetchone()
        if row is None: raise HTTPException(404,'Pedido não encontrado.')
        return response(OrderStore.public(row))
    app.add_middleware(PublicGuard)
    return app

app=create_admin_app()
