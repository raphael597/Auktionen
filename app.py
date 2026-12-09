import os, io, re, sqlite3, secrets, hmac, time, base64, logging
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from contextlib import contextmanager
from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import HTMLResponse, Response, JSONResponse
from PIL import Image, ImageOps
import qrcode

ROOT=Path(__file__).parent
DATA=Path(os.environ.get('DATA_DIR',ROOT/'data')); DATA.mkdir(parents=True,exist_ok=True)
DB=DATA/'auction.sqlite3'
PASSWORD=os.environ.get('ADMIN_PASSWORD','')
PUBLIC=os.environ.get('PUBLIC_URL','').rstrip('/')
ORGANIZER=os.environ.get('ORGANIZER','Veranstalter noch einzutragen')
CONTACT=os.environ.get('PRIVACY_CONTACT','Kontakt noch einzutragen')
if len(PASSWORD)<16 or PASSWORD.startswith('CHANGE-ME'): raise RuntimeError('ADMIN_PASSWORD mit mindestens 16 Zeichen setzen')
TERMS='Ich gebe ein verbindliches Gebot ab und verpflichte mich, den gebotenen Betrag zu bezahlen, wenn ich den Zuschlag erhalte.'
Image.MAX_IMAGE_PIXELS=20_000_000
app=FastAPI(docs_url=None,redoc_url=None,openapi_url=None)
@contextmanager
def db(write=False):
    c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    try:
        if write: c.execute('BEGIN IMMEDIATE')
        yield c; c.commit()
    except BaseException:
        c.rollback(); raise
    finally: c.close()
with db() as c:
    c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''CREATE TABLE IF NOT EXISTS trees(id INTEGER PRIMARY KEY,title TEXT NOT NULL,description TEXT NOT NULL,start INTEGER NOT NULL CHECK(start>0),photo BLOB,status TEXT NOT NULL DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS bids(id INTEGER PRIMARY KEY,tree INTEGER NOT NULL REFERENCES trees(id),name TEXT NOT NULL,phone TEXT NOT NULL,amount INTEGER NOT NULL CHECK(amount>0),source TEXT NOT NULL,created TEXT NOT NULL,consent TEXT NOT NULL,void INTEGER NOT NULL DEFAULT 0,reason TEXT,request_id TEXT UNIQUE NOT NULL);
    CREATE INDEX IF NOT EXISTS bid_tree ON bids(tree,void,amount DESC,id);
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,created TEXT NOT NULL,action TEXT NOT NULL,tree INTEGER,detail TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    INSERT OR IGNORE INTO settings VALUES('paused','0');
    CREATE TABLE IF NOT EXISTS limits(client TEXT PRIMARY KEY,minute INTEGER NOT NULL,count INTEGER NOT NULL);''')
def now(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def audit(c,action,tree=None,detail=''): c.execute('INSERT INTO audit(created,action,tree,detail) VALUES(?,?,?,?)',(now(),action,tree,detail))
def fail(code,msg): raise HTTPException(code,msg)
def tree(c,id):
    t=c.execute('SELECT * FROM trees WHERE id=?',(id,)).fetchone()
    if not t: fail(404,'Baum nicht gefunden.')
    return t
def winner(c,id): return c.execute('SELECT * FROM bids WHERE tree=? AND void=0 ORDER BY amount DESC,id LIMIT 1',(id,)).fetchone()
def paused(c): return c.execute("SELECT value FROM settings WHERE key='paused'").fetchone()[0]=='1'
def amount(v):
    try:
        d=Decimal(str(v).replace(',','.'))
        if not d.is_finite() or not Decimal('.01')<=d<=Decimal('100000') or d*100!=(d*100).to_integral_value(): raise ValueError()
        return int(d*100)
    except (ValueError,InvalidOperation,TypeError): fail(400,'Ungültiger Eurobetrag.')
def clean(v,n,required=True):
    if not isinstance(v,str) or len(v.strip())>n or (required and not v.strip()): fail(400,'Ungültige Eingabe.')
    return v.strip()
def auth(r:Request):
    try:
        a=r.headers.get('authorization',''); kind,encoded=a.split(' ',1)
        user,pw=base64.b64decode(encoded,validate=True).decode().split(':',1)
        if kind.lower()=='basic' and user=='admin' and hmac.compare_digest(pw.encode(),PASSWORD.encode()): return
    except (ValueError,UnicodeError): pass
    raise HTTPException(401,'Anmeldung erforderlich',headers={'WWW-Authenticate':'Basic realm="Auktionsleitung", charset="UTF-8"'})
@app.middleware('http')
async def protection(r:Request,call_next):
    if r.method=='POST':
        if r.headers.get('x-auction-request')!='1' or not r.headers.get('content-type','').startswith('application/json'):
            return JSONResponse({'detail':'Ungültige Anfrage.'},403)
        origin=r.headers.get('origin')
        if origin and origin not in {PUBLIC, str(r.base_url).rstrip('/')}:
            return JSONResponse({'detail':'Fremde Herkunft.'},403)
        # Enforce body cap even for chunked requests, before JSON decoding.
        try:
            size=int(r.headers.get('content-length','0'))
            if size<0 or size>12_000_000: raise ValueError()
        except ValueError: return JSONResponse({'detail':'Datei zu groß.'},413)
        if not r.headers.get('content-length'): return JSONResponse({'detail':'Content-Length erforderlich.'},411)
    res=await call_next(r)
    res.headers.update({'Cache-Control':'no-store','X-Content-Type-Options':'nosniff','X-Frame-Options':'DENY','Referrer-Policy':'no-referrer','X-Robots-Tag':'noindex, nofollow','Content-Security-Policy':"default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; img-src 'self' blob: data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"})
    return res
@app.exception_handler(HTTPException)
async def errors(r,exc): return JSONResponse({'detail':exc.detail},exc.status_code,headers=exc.headers)
def rows(c,private=False):
    result=[]; p=paused(c)
    for t in c.execute('SELECT id,title,description,start,status,photo IS NOT NULL AS photo FROM trees ORDER BY id'):
        x=dict(t); w=winner(c,t['id']); x.update(highest=w['amount'] if w else None,minimum=w['amount']+100 if w else t['start'],paused=p)
        if private:
            x['winner']=dict(w) if w else None
            x['bids']=[dict(b) for b in c.execute('SELECT * FROM bids WHERE tree=? ORDER BY id DESC',(t['id'],))]
        result.append(x)
    return result
@app.get('/')
@app.get('/baum/{id}')
def public_page(id:int=0): return HTMLResponse((ROOT/'index.html').read_text())
@app.get('/admin')
def admin_page(_=Depends(auth)): return HTMLResponse((ROOT/'index.html').read_text())
@app.get('/assets/{name}')
def assets(name:str):
    if name not in ('app.js','style.css'): fail(404,'Nicht gefunden')
    return Response((ROOT/name).read_text(),media_type='application/javascript' if name.endswith('.js') else 'text/css')
@app.get('/api/trees')
def public_data():
    with db() as c: return {'trees':rows(c),'paused':paused(c),'terms':TERMS,'organizer':ORGANIZER,'contact':CONTACT}
@app.get('/api/admin')
def admin_data(_=Depends(auth)):
    with db() as c: return {'trees':rows(c,True),'paused':paused(c),'public_url':PUBLIC,'audit':[dict(a) for a in c.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 100')]}
@app.get('/photo/{id}')
def photo(id:int):
    with db() as c:
        t=tree(c,id)
        if not t['photo']: fail(404,'Kein Bild')
        return Response(t['photo'],media_type='image/jpeg')
@app.get('/qr/{id}')
def qr(id:int,r:Request,_=Depends(auth)):
    if id:
        with db() as c: tree(c,id)
    base=PUBLIC or str(r.base_url).rstrip('/')
    img=qrcode.make(base+(f'/baum/{id}' if id else '/')); b=io.BytesIO(); img.save(b,format='PNG'); return Response(b.getvalue(),media_type='image/png')
def image_bytes(value):
    if not value: return None
    try:
        raw=base64.b64decode(value.split(',',1)[1],validate=True)
        if len(raw)>8_000_000: raise ValueError()
        with Image.open(io.BytesIO(raw)) as im:
            if im.format not in ('JPEG','PNG','WEBP') or im.width*im.height>20_000_000: raise ValueError()
            im=ImageOps.exif_transpose(im).convert('RGB'); im.thumbnail((1600,1600)); b=io.BytesIO(); im.save(b,'JPEG',quality=84); return b.getvalue()
    except Exception: fail(400,'Bild ungültig. JPG, PNG oder WebP bis 8 MB verwenden.')
@app.post('/api/admin/tree')
def save_tree(p:dict,_=Depends(auth)):
    title=clean(p.get('title'),100); description=clean(p.get('description',''),1000,False); start=amount(p.get('start')); photo=image_bytes(p.get('photo'))
    with db(True) as c:
        if p.get('id'):
            id=int(p['id']); t=tree(c,id)
            if c.execute('SELECT 1 FROM bids WHERE tree=? LIMIT 1',(id,)).fetchone() and start!=t['start']: fail(409,'Startpreis nach erstem Gebot unveränderlich.')
            c.execute('UPDATE trees SET title=?,description=?,start=?,photo=COALESCE(?,photo) WHERE id=?',(title,description,start,photo,id)); audit(c,'Baum bearbeitet',id)
        else:
            id=c.execute('INSERT INTO trees(title,description,start,photo) VALUES(?,?,?,?)',(title,description,start,photo)).lastrowid; audit(c,'Baum angelegt',id)
    return {'id':id}
def add_bid(c,id,p,source):
    t=tree(c,id); name=clean(p.get('name'),100); phone=clean(p.get('phone'),40); a=amount(p.get('amount')); rid=clean(p.get('request_id'),80)
    if len(name)<2 or not re.fullmatch(r'[+0-9 ()/.-]{6,40}',phone) or len(re.sub(r'\D','',phone))<6: fail(400,'Bitte gültige Telefonnummer und Namen eingeben.')
    if p.get('consent') is not True: fail(400,'Verbindlichkeit muss bestätigt werden.')
    old=c.execute('SELECT * FROM bids WHERE request_id=?',(rid,)).fetchone()
    if old:
        if (old['tree'],old['name'],old['phone'],old['amount'],old['source'])!=(id,name,phone,a,source): fail(409,'Anfrage-ID bereits verwendet.')
        return {'id':old['id'],'amount':old['amount'],'void':bool(old['void'])}
    if t['status']!='open' or (source=='online' and paused(c)): fail(409,'Auktion ist geschlossen oder pausiert.')
    w=winner(c,id); minimum=w['amount']+100 if w else t['start']
    if a<minimum: fail(409,f'Gebot zu niedrig. Mindestgebot: {minimum/100:.2f} €'.replace('.',','))
    bid=c.execute('INSERT INTO bids(tree,name,phone,amount,source,created,consent,request_id) VALUES(?,?,?,?,?,?,?,?)',(id,name,phone,a,source,now(),TERMS,rid)).lastrowid
    audit(c,'Gebot '+source,id,str(bid)); return {'id':bid,'amount':a,'void':False}
@app.post('/api/bid/{id}')
def bid(id:int,p:dict,r:Request):
    with db(True) as c:
        minute=int(time.time()//60); client=r.client.host if r.client else 'unknown'; cap=int(os.environ.get('BIDS_PER_IP_MINUTE','60'))
        c.execute('DELETE FROM limits WHERE minute<?',(minute-2,)); old=c.execute('SELECT * FROM limits WHERE client=?',(client,)).fetchone(); n=old['count']+1 if old and old['minute']==minute else 1
        if n>cap: fail(429,'Zu viele Gebote. Bitte kurz warten.')
        c.execute('INSERT OR REPLACE INTO limits VALUES(?,?,?)',(client,minute,n))
    with db(True) as c: return add_bid(c,id,p,'online')
@app.post('/api/admin/bid/{id}')
def manual(id:int,p:dict,_=Depends(auth)):
    with db(True) as c: return add_bid(c,id,p,'analog')
@app.post('/api/admin/void/{id}')
def void(id:int,p:dict,_=Depends(auth)):
    reason=clean(p.get('reason'),300)
    with db(True) as c:
        b=c.execute('SELECT * FROM bids WHERE id=?',(id,)).fetchone()
        if not b or b['void']: fail(409,'Gebot fehlt oder bereits storniert.')
        if tree(c,b['tree'])['status']!='open': fail(409,'Geschlossene Auktion zuerst wieder öffnen.')
        c.execute('UPDATE bids SET void=1,reason=? WHERE id=?',(reason,id)); audit(c,'Gebot storniert',b['tree'],str(id)+': '+reason)
        if p.get('replacement') is not None:
            add_bid(c,b['tree'],p['replacement'],'analog')
    return {'ok':True}
@app.post('/api/admin/status/{id}')
def status(id:int,p:dict,_=Depends(auth)):
    action=p.get('action')
    if action not in ('open','closed'): fail(400,'Ungültiger Status')
    with db(True) as c:
        t=tree(c,id)
        if action=='closed' and 'expected_winner' not in p: fail(400,'Aktuellen Zuschlag bestätigen.')
        w=winner(c,id)
        if action=='closed' and p['expected_winner']!=(w['id'] if w else None): fail(409,'Neues Gebot eingegangen! Bitte aktuellen Zuschlag erneut prüfen.')
        c.execute('UPDATE trees SET status=? WHERE id=?',(action,id)); audit(c,'Zuschlag/Ende' if action=='closed' else 'Wieder geöffnet',id,str(w['id']) if w else 'kein Gebot')
    return {'ok':True}
@app.post('/api/admin/pause')
def pause(p:dict,_=Depends(auth)):
    if type(p.get('paused')) is not bool: fail(400,'Ungültiger Status')
    with db(True) as c: c.execute("UPDATE settings SET value=? WHERE key='paused'",('1' if p['paused'] else '0',)); audit(c,'Online pausiert' if p['paused'] else 'Online freigegeben')
    return {'ok':True}
@app.get('/api/admin/export')
def export(_=Depends(auth)):
    import csv
    s=io.StringIO(); w=csv.writer(s,delimiter=';'); w.writerow(['Los','Baum','Status','Name','Telefon','EUR','Quelle','Zeit'])
    def safe(v):
        v=str(v); return "'"+v if v.lstrip().startswith(('=','+','-','@','\t','\r','\n')) else v
    with db() as c:
        for t in rows(c,True):
            b=t['winner'];
            if t['status']=='closed' and b: w.writerow([t['id'],safe(t['title']),t['status'],safe(b['name']),safe(b['phone']),f"{b['amount']/100:.2f}".replace('.',','),b['source'],b['created']])
    return Response('\ufeff'+s.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="zuschlaege.csv"'})
