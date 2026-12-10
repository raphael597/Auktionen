import os, io, re, sqlite3, secrets, hmac, time, base64, logging, json, hashlib
import asyncio
from unicodedata import normalize
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ipaddress import ip_address, ip_network
from pathlib import Path
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from contextlib import asynccontextmanager, contextmanager, suppress
from threading import BoundedSemaphore, Lock
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import FileResponse, HTMLResponse, Response, JSONResponse, RedirectResponse, StreamingResponse
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from PIL import Image, ImageOps
import qrcode

ROOT=Path(__file__).parent
DATA=Path(os.environ.get('DATA_DIR', ROOT/'data')).resolve()
DB=DATA/'auction.sqlite3'
PASSWORD=os.environ.get('ADMIN_PASSWORD','')
TEAM_PASSWORD = os.environ.get('TEAM_PASSWORD', '')
STAFF_COOKIE = 'auction_staff'
STAFF_SESSION_SECONDS = 12 * 60 * 60
ORGANIZER=os.environ.get('ORGANIZER','Veranstalter noch einzutragen')
CONTACT=os.environ.get('PRIVACY_CONTACT','Kontakt noch einzutragen')
if len(PASSWORD)<16 or PASSWORD.startswith('CHANGE-ME'): raise RuntimeError('ADMIN_PASSWORD mit mindestens 16 Zeichen setzen')
if TEAM_PASSWORD and (len(TEAM_PASSWORD) < 8 or TEAM_PASSWORD == PASSWORD):
    logging.getLogger(__name__).warning('Der Teamzugang braucht ein eigenes TEAM_PASSWORD mit mindestens 8 Zeichen.')
    TEAM_PASSWORD = ''

if os.environ.get('REQUIRE_PERSISTENT_DATA') == '1':
    # Mountinfo also detects bind mounts on the same filesystem as their parent.
    mount_path = str(DATA).replace('\\', '\\134').replace(' ', '\\040').replace('\t', '\\011').replace('\n', '\\012')
    with Path('/proc/self/mountinfo').open() as mounts:
        for line in mounts:
            location, _, filesystem = line.partition(' - ')
            if location.split()[4] == mount_path and filesystem.split()[0] not in ('tmpfs', 'ramfs'):
                break
        else:
            raise RuntimeError(f'Kein dauerhaftes Datenvolume an {DATA}. In Coolify unter Persistent Storage einen Volume Mount mit diesem Ziel einrichten.')
DATA.mkdir(parents=True, exist_ok=True)

def public_location(configured, coolify_url, coolify_fqdn):
    configured = configured.strip().rstrip('/')
    origins = []
    # Older Coolify versions swapped which of these variables contains the scheme.
    for domain in (coolify_url + ',' + coolify_fqdn).split(','):
        try:
            url = urlsplit(domain.strip())
            host = url.hostname
        except ValueError:
            continue
        if url.scheme not in ('http', 'https') or not host or url.username is not None:
            continue
        if ':' in host:
            host = f'[{host}]'
        origin = f'{url.scheme}://{host}'
        if origin not in origins:
            origins.append(origin)
    if not origins or configured in origins:
        return configured, {*origins, configured}
    primary = next((origin for origin in origins if origin.startswith('https://')), origins[0])
    return primary, set(origins)

PUBLIC, PUBLIC_ORIGINS = public_location(
    os.environ.get('PUBLIC_URL', ''), os.environ.get('COOLIFY_URL', ''), os.environ.get('COOLIFY_FQDN', ''),
)

TERMS='Ich gebe ein verbindliches Gebot ab und verpflichte mich, den gebotenen Betrag zu bezahlen, wenn ich den Zuschlag erhalte.'
Image.MAX_IMAGE_PIXELS=20_000_000
MAX_PHOTOS = 8
PREPARED_LOT_COUNT = 5
AUCTION_ZONE = ZoneInfo('Europe/Berlin')
MAX_LIVE_CONNECTIONS = int(os.environ.get('MAX_LIVE_CONNECTIONS', '512'))
bid_queue = ThreadPoolExecutor(max_workers=1, thread_name_prefix='auction-bids')
bid_slots = BoundedSemaphore(80)
online_bid_slots = BoundedSemaphore(64)
stream_lock = Lock()
stream_listeners = {}
public_revision = 0
public_cache_lock = Lock()
public_cache = None

def notify_views():
    global public_revision
    with stream_lock:
        public_revision += 1
        for signal, loop in stream_listeners.items():
            with suppress(RuntimeError):
                loop.call_soon_threadsafe(signal.set)

def remove_stream(signal):
    with stream_lock:
        stream_listeners.pop(signal, None)

async def auction_events(signal):
    try:
        yield 'retry: 1000\nevent: update\ndata: {}\n\n'
        while True:
            try:
                await asyncio.wait_for(signal.wait(), timeout=12)
            except TimeoutError:
                yield 'event: heartbeat\ndata: {}\n\n'
            else:
                signal.clear()
                yield 'event: update\ndata: {}\n\n'
    finally:
        remove_stream(signal)

class MinuteLimit:
    def __init__(self):
        self.lock = Lock()
        self.minute = None
        self.counts = {}

    def check(self, key, maximum, message):
        now = int(time.time())
        minute = now // 60
        with self.lock:
            if self.minute != minute:
                self.minute = minute
                self.counts.clear()
            used = self.counts.get(key, 0)
            if used >= maximum or (key not in self.counts and len(self.counts) >= 4096):
                raise HTTPException(429, message, headers={'Retry-After': str(60 - now % 60)})
            self.counts[key] = used + 1

login_limit = MinuteLimit()
bid_limit = MinuteLimit()

def client_key(r):
    host = r.client.host if r.client else 'unknown'
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if address.version == 4:
        return str(address)
    if address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(ip_network((address, 64), strict=False))

@contextmanager
def db(write=False, notify=True):
    c=sqlite3.connect(DB,timeout=15); c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    try:
        if write: c.execute('BEGIN IMMEDIATE')
        yield c
        c.commit()
        if write and notify and c.total_changes:
            notify_views()
    except BaseException:
        c.rollback(); raise
    finally: c.close()
with db() as c:
    c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''CREATE TABLE IF NOT EXISTS trees(id INTEGER PRIMARY KEY,title TEXT NOT NULL,description TEXT NOT NULL,start INTEGER NOT NULL CHECK(start>0),photo BLOB,status TEXT NOT NULL DEFAULT 'open',location TEXT NOT NULL DEFAULT '');
    CREATE TABLE IF NOT EXISTS tree_gallery(id INTEGER PRIMARY KEY AUTOINCREMENT,tree INTEGER NOT NULL REFERENCES trees(id),position INTEGER NOT NULL,image BLOB NOT NULL);
    CREATE INDEX IF NOT EXISTS gallery_order ON tree_gallery(tree,position,id);
    CREATE TABLE IF NOT EXISTS bids(id INTEGER PRIMARY KEY,tree INTEGER NOT NULL REFERENCES trees(id),name TEXT NOT NULL,phone TEXT NOT NULL,amount INTEGER NOT NULL CHECK(amount>0),source TEXT NOT NULL,created TEXT NOT NULL,consent TEXT NOT NULL,void INTEGER NOT NULL DEFAULT 0,reason TEXT,request_id TEXT UNIQUE NOT NULL,email TEXT NOT NULL DEFAULT '');
    CREATE INDEX IF NOT EXISTS bid_tree ON bids(tree,void,amount DESC,id);
    CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY,created TEXT NOT NULL,action TEXT NOT NULL,tree INTEGER,detail TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
    INSERT OR IGNORE INTO settings VALUES('paused','0');
    CREATE TABLE IF NOT EXISTS staff_sessions(id TEXT PRIMARY KEY, expires INTEGER NOT NULL);
    CREATE TABLE IF NOT EXISTS trashed_lots(tree INTEGER PRIMARY KEY REFERENCES trees(id), removed_at TEXT NOT NULL, batch TEXT);
    INSERT OR IGNORE INTO settings(key,value) SELECT 'last_tree_id',COALESCE(MAX(id),0) FROM trees;
    UPDATE settings SET value=MAX(CAST(value AS INTEGER),(SELECT COALESCE(MAX(id),0) FROM trees))
    WHERE key='last_tree_id';''')
with db(write=True, notify=False) as c:
    if not any(column['name'] == 'email' for column in c.execute('PRAGMA table_info(bids)')):
        c.execute("ALTER TABLE bids ADD COLUMN email TEXT NOT NULL DEFAULT ''")
    if not any(column['name'] == 'location' for column in c.execute('PRAGMA table_info(trees)')):
        c.execute("ALTER TABLE trees ADD COLUMN location TEXT NOT NULL DEFAULT ''")
    if not any(column['name'] == 'location' for column in c.execute('PRAGMA table_info(numbered_lots)')):
        c.execute('DROP VIEW IF EXISTS numbered_lots')
        c.execute('''CREATE VIEW numbered_lots AS
            SELECT id,title,description,start,status,location,photo IS NOT NULL AS photo,
                   ROW_NUMBER() OVER (ORDER BY id) AS lot_number
            FROM trees''')
def utc_now(): return datetime.now(timezone.utc)
def now(): return utc_now().isoformat(timespec='seconds')
def audit(c,action,tree=None,detail=''): c.execute('INSERT INTO audit(created,action,tree,detail) VALUES(?,?,?,?)',(now(),action,tree,detail))
def fail(code,msg): raise HTTPException(code,msg)
def tree(c, id, include_trashed=False):
    t = c.execute(
        'SELECT trees.*, trash.tree IS NOT NULL AS trashed FROM trees '
        'LEFT JOIN trashed_lots AS trash ON trash.tree=trees.id WHERE trees.id=?', (id,),
    ).fetchone()
    if not t or (t['trashed'] and not include_trashed):
        fail(404, 'Baum nicht gefunden.')
    return t

def insert_tree(c, title, description, start, photo=None, status='open', *, location=''):
    # QR links use the persistent identifier even when a visible lot number is reused.
    c.execute("UPDATE settings SET value=CAST(value AS INTEGER)+1 WHERE key='last_tree_id'")
    id = int(c.execute("SELECT value FROM settings WHERE key='last_tree_id'").fetchone()['value'])
    c.execute(
        'INSERT INTO trees(id,title,description,start,photo,status,location) VALUES(?,?,?,?,?,?,?)',
        (id, title, description, start, photo, status, location),
    )
    return id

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
    if re.search(r'[\ud800-\udfff]', v): fail(400, 'Ungültige Eingabe.')
    return v.strip()

def auction_timing(c):
    settings = dict(c.execute("SELECT key,value FROM settings WHERE key IN ('closes_at','closed_at')"))
    return {'closes_at': settings.get('closes_at'), 'closed_at': settings.get('closed_at')}

def deadline_passed(timing, instant):
    deadline = timing['closes_at']
    return deadline is not None and instant >= datetime.fromisoformat(deadline)

def require_running(timing, instant):
    if timing['closed_at'] or deadline_passed(timing, instant):
        fail(409, 'Die Auktion ist beendet.')

def close_due_auction():
    with db() as c:
        timing = auction_timing(c)
    if timing['closed_at'] or not deadline_passed(timing, utc_now()):
        return
    with db(True) as c:
        timing = auction_timing(c)
        if timing['closed_at'] or not deadline_passed(timing, utc_now()):
            return
        closed = c.execute(
            "UPDATE trees SET status='closed' WHERE status='open' AND id NOT IN (SELECT tree FROM trashed_lots)",
        ).rowcount
        c.execute("INSERT INTO settings(key,value) VALUES('closed_at',?)", (timing['closes_at'],))
        audit(c, 'Auktion beendet', detail=f'{closed} offene Lose geschlossen')

async def close_auction_on_schedule():
    while True:
        try:
            await asyncio.to_thread(close_due_auction)
        except sqlite3.Error:
            logging.getLogger(__name__).exception('Das Auktionsende konnte nicht gespeichert werden.')
        await asyncio.sleep(1)

@asynccontextmanager
async def lifespan(_app):
    job = asyncio.create_task(close_auction_on_schedule())
    try:
        yield
    finally:
        job.cancel()
        with suppress(asyncio.CancelledError):
            await job

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)

def session_digest(token, password, role):
    # Keep existing admin sessions valid and bind team sessions to their role.
    message = token if role == 'admin' else f'team:{token}'
    return hmac.digest(password.encode(), message.encode(), 'sha256').hex()

def session_ids(r):
    token = r.cookies.get(STAFF_COOKIE, '')
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        return None, None
    admin_id = session_digest(token, PASSWORD, 'admin')
    team_id = session_digest(token, TEAM_PASSWORD, 'team') if TEAM_PASSWORD else None
    return admin_id, team_id

def signed_in(r):
    admin_id, team_id = session_ids(r)
    if not admin_id:
        return None
    with db() as c:
        session = c.execute(
            'SELECT id FROM staff_sessions WHERE id IN (?,?) AND expires>?',
            (admin_id, team_id, int(time.time())),
        ).fetchone()
    if session:
        return 'admin' if session['id'] == admin_id else 'team'
    return None

def auth(r: Request):
    role = signed_in(r)
    if not role:
        fail(401, 'Bitte melde dich bei der Auktionsleitung an.')
    return role

def require_admin(role=Depends(auth)):
    if role != 'admin':
        fail(403, 'Diese Funktion ist der Auktionsleitung vorbehalten.')

def secure_staff_cookie(r):
    return PUBLIC.startswith('https://') or r.url.scheme == 'https' or r.url.hostname not in ('localhost', '127.0.0.1', '::1')

SECURITY_HEADERS = {
    'X-Content-Type-Options': 'nosniff',
    'X-Frame-Options': 'DENY',
    'Referrer-Policy': 'no-referrer',
    'X-Robots-Tag': 'noindex, nofollow',
    'Permissions-Policy': 'camera=(self), microphone=()',
    'Content-Security-Policy': "default-src 'self'; style-src 'self' 'unsafe-inline'; script-src 'self'; "
                               "img-src 'self' blob: data:; media-src 'self' blob:; "
                               "frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
}

class RequestProtection:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)

        async def secure_send(message):
            if message['type'] == 'http.response.start':
                headers = MutableHeaders(scope=message)
                headers.setdefault('Cache-Control', 'no-store')
                headers.update(SECURITY_HEADERS)
            await send(message)

        if scope['method'] != 'POST':
            return await self.app(scope, receive, secure_send)

        async def reject(status, detail):
            response = JSONResponse({'detail': detail}, status_code=status)
            await response(scope, receive, secure_send)

        request = Request(scope)
        media_type = request.headers.get('content-type', '').split(';', 1)[0].strip().lower()
        if request.headers.get('x-auction-request') != '1' or media_type != 'application/json':
            return await reject(403, 'Ungültige Anfrage.')
        origin = request.headers.get('origin')
        if origin and origin not in PUBLIC_ORIGINS and origin != str(request.base_url).rstrip('/'):
            return await reject(403, 'Fremde Herkunft.')
        length = request.headers.get('content-length')
        if length is None:
            return await reject(411, 'Content-Length erforderlich.')
        ceiling = 12_000_000 if request.url.path == '/api/admin/tree' else 32_768
        if not re.fullmatch(r'[0-9]{1,10}', length) or int(length) > ceiling:
            return await reject(413, 'Anfrage zu groß.')

        total = 0

        async def limited_receive():
            nonlocal total
            message = await receive()
            if message['type'] == 'http.request':
                total += len(message.get('body', b''))
                if total > ceiling:
                    fail(413, 'Anfrage zu groß.')
            return message

        return await self.app(scope, limited_receive, secure_send)

app.add_middleware(RequestProtection)
@app.exception_handler(HTTPException)
async def errors(r,exc): return JSONResponse({'detail':exc.detail},exc.status_code,headers=exc.headers)
def rows(c, private=False, include_demo=False, include_drafts=False):
    result=[]; p=paused(c)
    galleries = {}
    for entry in c.execute('SELECT tree,id FROM tree_gallery ORDER BY tree,position,id'):
        galleries.setdefault(entry['tree'], []).append(entry['id'])
    for t in c.execute(
        'SELECT * FROM numbered_lots '
        'WHERE id NOT IN (SELECT tree FROM trashed_lots) ORDER BY id',
    ):
        if t['status'] == 'demo' and not (private or include_demo):
            continue
        if t['status'] == 'draft' and not private:
            if include_drafts:
                result.append({'id': t['id'], 'lot_number': t['lot_number'], 'title': t['title'], 'status': 'draft'})
            continue
        photos = galleries.get(t['id'], [0] if t['photo'] else [])
        x=dict(t); w=winner(c,t['id']); x.update(highest=w['amount'] if w else None,minimum=w['amount']+100 if w else t['start'],paused=p,photo=bool(photos),photos=photos)
        if private:
            x['winner']=dict(w) if w else None
            x['bids']=[dict(b) for b in c.execute('SELECT * FROM bids WHERE tree=? ORDER BY id DESC',(t['id'],))]
        result.append(x)
    return result
@app.get('/')
@app.get('/baum/{id}')
def public_page(id:int=0): return HTMLResponse((ROOT/'index.html').read_text())

@app.get('/anzeige')
def presentation_page(r: Request):
    if not signed_in(r):
        return RedirectResponse('/admin?weiter=anzeige', status_code=303)
    return public_page()

@app.get('/admin')
def admin_page(r: Request):
    page = 'index.html' if signed_in(r) else 'admin-login.html'
    return HTMLResponse((ROOT / page).read_text())

@app.post('/api/admin/login')
def login(p: dict, r: Request):
    login_limit.check(client_key(r), 10, 'Zu viele Anmeldeversuche. Bitte warte kurz.')
    password = p.get('password')
    supplied = password.encode('utf-8', 'surrogatepass') if isinstance(password, str) else b''
    if hmac.compare_digest(supplied, PASSWORD.encode()):
        role = 'admin'
        session_password = PASSWORD
    elif TEAM_PASSWORD and hmac.compare_digest(supplied, TEAM_PASSWORD.encode()):
        role = 'team'
        session_password = TEAM_PASSWORD
    else:
        fail(401, 'Das Passwort stimmt nicht.')
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with db(True, notify=False) as c:
        c.execute('DELETE FROM staff_sessions WHERE expires<=? OR id IN (?,?)', (now, *session_ids(r)))
        c.execute('INSERT INTO staff_sessions VALUES(?,?)', (session_digest(token, session_password, role), now + STAFF_SESSION_SECONDS))
    result = JSONResponse({'ok': True})
    result.set_cookie(STAFF_COOKIE, token, max_age=STAFF_SESSION_SECONDS, httponly=True,
                      secure=secure_staff_cookie(r), samesite='lax')
    return result

@app.post('/api/admin/logout')
def logout(r: Request):
    ids = session_ids(r)
    if ids[0]:
        with db(True, notify=False) as c:
            c.execute('DELETE FROM staff_sessions WHERE id IN (?,?)', ids)
    result = JSONResponse({'ok': True})
    result.delete_cookie(STAFF_COOKIE, httponly=True, secure=secure_staff_cookie(r), samesite='lax')
    return result

@app.get('/assets/{name}')
def assets(name:str):
    if name in ('app.js', 'admin-login.js', 'admin-qr.js', 'style.css'):
        return FileResponse(ROOT / name, media_type='application/javascript' if name.endswith('.js') else 'text/css')
    media_type = {'schibsted-grotesk.woff2': 'font/woff2', 'auction-hero.webp': 'image/webp',
                  'jsqr.js': 'application/javascript', 'jsqr-LICENSE.txt': 'text/plain'}.get(name)
    if media_type:
        return FileResponse(ROOT / 'assets' / name, media_type=media_type)
    fail(404, 'Nicht gefunden')

@dataclass(frozen=True)
class PublicSnapshot:
    revision: int
    info: dict
    lots: dict
    numbers: dict
    catalog: bytes

def cached_public_snapshot():
    snapshot = public_cache
    with stream_lock:
        if snapshot is None or snapshot.revision != public_revision:
            return None
    if snapshot.info['closed_at'] or not deadline_passed(snapshot.info, utc_now()):
        return snapshot
    return None

def public_snapshot():
    global public_cache
    with public_cache_lock:
        snapshot = cached_public_snapshot()
        if snapshot is not None:
            return snapshot
        close_due_auction()
        with stream_lock:
            revision = public_revision
        with db() as c:
            c.execute('BEGIN')
            lots = {lot['id']: lot for lot in rows(c, include_demo=True, include_drafts=True)}
            numbers = {row['lot_number']: row['id'] for row in c.execute('SELECT lot_number,id FROM numbered_lots')}
            info = {'paused': paused(c), 'terms': TERMS, 'organizer': ORGANIZER, 'contact': CONTACT, **auction_timing(c)}
        visible = [lot for lot in lots.values() if lot['status'] not in ('demo', 'draft')]
        public_cache = PublicSnapshot(revision, info, lots, numbers, JSONResponse({**info, 'trees': visible}).body)
        return public_cache

def linked_lot_id(snapshot, number, ref):
    if not 1 <= number < 2**63:
        return None
    if ref is not None:
        if not re.fullmatch(r'[1-9][0-9]{0,18}', ref) or int(ref) >= 2**63:
            return None
        id = int(ref)
    else:
        # Older QR codes used the database ID as the path.
        id = snapshot.numbers.get(number, number)
    return id if id in snapshot.lots else None

@app.get('/api/trees')
async def public_data(include_demo: bool = False, draft_id: int | None = None,
                      lot_number: int | None = None, ref: str | None = None):
    snapshot = cached_public_snapshot()
    if snapshot is None:
        snapshot = await run_in_threadpool(public_snapshot)
    if not include_demo and draft_id is None and lot_number is None:
        return Response(snapshot.catalog, media_type='application/json')
    selected = linked_lot_id(snapshot, lot_number, ref) if lot_number is not None else draft_id
    visible = [lot for lot in snapshot.lots.values()
               if (lot['status'] != 'draft' or lot['id'] == selected)
               and (lot['status'] != 'demo' or include_demo)]
    view = {**snapshot.info, 'trees': visible}
    if lot_number is not None:
        view['selected_lot'] = selected
    return view

@app.get('/api/events')
async def events():
    signal = asyncio.Event()
    with stream_lock:
        if len(stream_listeners) >= MAX_LIVE_CONNECTIONS:
            raise HTTPException(503, 'Live-Verbindung ausgelastet.', headers={'Retry-After': '5'})
        stream_listeners[signal] = asyncio.get_running_loop()
    return StreamingResponse(auction_events(signal), media_type='text/event-stream',
                             headers={'X-Accel-Buffering': 'no'}, background=BackgroundTask(remove_stream, signal))

@app.get('/api/presentation')
def presentation_data(_=Depends(auth)):
    close_due_auction()
    with db() as c:
        c.execute('BEGIN')
        # A leading bid with the largest ID was accepted most recently.
        featured = c.execute("""
            SELECT t.id FROM trees t
            JOIN bids b ON b.id = (
                SELECT id FROM bids WHERE tree=t.id AND void=0 ORDER BY amount DESC,id LIMIT 1
            )
            WHERE t.status IN ('open','closed') AND t.id NOT IN (SELECT tree FROM trashed_lots)
            ORDER BY b.id DESC LIMIT 1
        """).fetchone()
        return {'trees': rows(c), 'paused': paused(c), 'featured_lot': featured['id'] if featured else None,
                **auction_timing(c)}

@app.get('/api/admin')
def admin_data(role=Depends(auth)):
    close_due_auction()
    with db() as c:
        c.execute('BEGIN')
        is_admin = role == 'admin'
        view = {'role': role, 'trees': rows(c, private=is_admin), 'paused': paused(c), 'public_url': PUBLIC,
                'public_origins': sorted(filter(None, PUBLIC_ORIGINS)), **auction_timing(c)}
        if is_admin:
            view['audit'] = [dict(a) for a in c.execute("""
                SELECT a.*,t.lot_number FROM audit a LEFT JOIN numbered_lots t ON t.id=a.tree
                ORDER BY a.id DESC LIMIT 100
            """)]
            view['prepared_lots'] = prepared_lots(c)
            view['trash'] = [dict(t) for t in c.execute("""
                SELECT t.id,t.lot_number,t.title,trash.removed_at,trash.batch FROM trashed_lots trash
                JOIN numbered_lots t ON t.id=trash.tree ORDER BY trash.removed_at DESC,t.id DESC
            """)]
        else:
            view['onsite_contacts'] = [dict(b) for b in c.execute(
                "SELECT id,name,phone,email FROM bids WHERE source='analog' AND void=0 "
                'AND tree NOT IN (SELECT tree FROM trashed_lots) ORDER BY id DESC',
            )]
        return view

@app.post('/api/admin/deadline')
def save_deadline(p: dict, _=Depends(require_admin)):
    date, time_of_day = p.get('date'), p.get('time')
    restart = p.get('restart', False)
    if type(restart) is not bool:
        fail(400, 'Ungültige Neustart-Einstellung.')
    if not isinstance(date, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
        fail(400, 'Bitte ein gültiges Datum wählen.')
    if not isinstance(time_of_day, str) or not re.fullmatch(r'\d{2}:\d{2}', time_of_day):
        fail(400, 'Bitte eine gültige Uhrzeit wählen.')
    try:
        local = datetime.fromisoformat(f'{date}T{time_of_day}').replace(tzinfo=AUCTION_ZONE)
        deadline = local.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        fail(400, 'Bitte ein gültiges Datum und eine gültige Uhrzeit wählen.')
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        fail(400, 'Bitte eine eindeutige Uhrzeit außerhalb der Zeitumstellung wählen.')
    with db(True) as c:
        instant = utc_now()
        timing = auction_timing(c)
        if restart:
            if not timing['closed_at']:
                fail(409, 'Die Auktion läuft bereits.')
        else:
            require_running(timing, instant)
        if deadline <= instant:
            fail(400, 'Das Auktionsende muss in der Zukunft liegen.')
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('closes_at',?)", (deadline.isoformat(),))
        label = local.strftime('%d.%m.%Y um %H:%M Uhr')
        if restart:
            # A manual close recorded before the shared deadline remains in effect.
            reopened = c.execute("""
                UPDATE trees SET status='open'
                WHERE status='closed' AND id NOT IN (SELECT tree FROM trashed_lots) AND COALESCE((
                    SELECT action FROM audit
                    WHERE tree=trees.id AND action IN ('Zuschlag/Ende', 'Wieder geöffnet')
                    ORDER BY id DESC LIMIT 1
                ), '') != 'Zuschlag/Ende'
            """).rowcount
            c.execute("DELETE FROM settings WHERE key='closed_at'")
            c.execute("UPDATE settings SET value='0' WHERE key='paused'")
            audit(c, 'Auktion wieder gestartet', detail=f'{reopened} Lose wieder geöffnet · {label}')
        else:
            audit(c, 'Auktionsende festgelegt', detail=label)
    return {'closes_at': deadline.isoformat()}
@app.get('/photo/{id}')
def photo(id: int, r: Request):
    with db() as c:
        c.execute('BEGIN')
        lot = tree(c, id)
        if lot['status'] == 'draft' and signed_in(r) != 'admin':
            fail(404, 'Kein Bild')
        cover = c.execute('SELECT image FROM tree_gallery WHERE tree=? ORDER BY position,id LIMIT 1', (id,)).fetchone()
        image = cover['image'] if cover else lot['photo']
        if not image: fail(404,'Kein Bild')
        return photo_response(image, r, private=lot['status'] == 'draft')
@app.get('/photo/{id}/{photo_id}')
def gallery_photo(id: int, photo_id: int, r: Request):
    with db() as c:
        image = c.execute(
            'SELECT g.image,t.status FROM tree_gallery g JOIN trees t ON t.id=g.tree '
            'WHERE g.tree=? AND g.id=? AND g.tree NOT IN (SELECT tree FROM trashed_lots)',
            (id, photo_id),
        ).fetchone()
        if not image or (image['status'] == 'draft' and signed_in(r) != 'admin'):
            fail(404, 'Kein Bild')
        return photo_response(image['image'], r, private=image['status'] == 'draft')

def photo_response(image, r, private):
    if private:
        return Response(image, media_type='image/jpeg')
    etag = '"' + hashlib.blake2s(image).hexdigest() + '"'
    headers = {'ETag': etag, 'Cache-Control': 'public, no-cache, must-revalidate'}
    sent_tags = {tag.strip().removeprefix('W/') for tag in r.headers.get('if-none-match', '').split(',')}
    if etag in sent_tags or '*' in sent_tags:
        return Response(status_code=304, headers=headers)
    return Response(image, media_type='image/jpeg', headers=headers)

@app.get('/qr/{id}')
def qr(id: int, r: Request, _=Depends(require_admin)):
    path = '/'
    if id:
        with db() as c:
            lot = c.execute(
                'SELECT lot_number FROM numbered_lots WHERE id=? AND id NOT IN (SELECT tree FROM trashed_lots)', (id,),
            ).fetchone()
        if not lot:
            fail(404, 'Baum nicht gefunden.')
        path = f'/baum/{lot["lot_number"]}?ref={id}'
    base = PUBLIC or str(r.base_url).rstrip('/')
    image = qrcode.make(base + path)
    output = io.BytesIO()
    image.save(output, format='PNG')
    return Response(output.getvalue(), media_type='image/png')
def image_bytes(value):
    if not value: return None
    try:
        raw=base64.b64decode(value.split(',',1)[1],validate=True)
        if len(raw)>8_000_000: raise ValueError()
        with Image.open(io.BytesIO(raw), formats=('JPEG', 'PNG', 'WEBP')) as im:
            if im.width*im.height>20_000_000: raise ValueError()
            im=ImageOps.exif_transpose(im).convert('RGB'); im.thumbnail((1600,1600)); b=io.BytesIO(); im.save(b,'JPEG',quality=84); return b.getvalue()
    except Exception: fail(400,'Bild ungültig. JPG, PNG oder WebP bis 8 MB verwenden.')

def gallery_data(p):
    entries = p.get('gallery')
    expected = p.get('previous_gallery')
    if not isinstance(entries, list) or len(entries) > MAX_PHOTOS:
        fail(400, f'Bis zu {MAX_PHOTOS} Fotos pro Los sind möglich.')
    if not isinstance(expected, list) or len(expected) > MAX_PHOTOS or any(type(entry) is not int for entry in expected):
        fail(400, 'Ungültiger Stand der Bildergalerie.')
    keep = [entry for entry in entries if type(entry) is int]
    if len(keep) != len(set(keep)) or any(entry not in expected for entry in keep):
        fail(400, 'Ungültige Bildauswahl.')
    images = []
    for entry in entries:
        if type(entry) is int:
            images.append(entry)
        elif isinstance(entry, str) and entry:
            images.append(image_bytes(entry))
        else:
            fail(400, 'Ungültiges Foto.')
    return expected, images

def save_gallery(c, id, legacy_photo, expected, images):
    current = [entry['id'] for entry in c.execute(
        'SELECT id FROM tree_gallery WHERE tree=? ORDER BY position,id', (id,)
    )]
    if expected != (current or ([0] if legacy_photo else [])):
        fail(409, 'Die Bilder wurden inzwischen geändert. Schließe das Formular und öffne das Los erneut.')
    retained = {image for image in images if type(image) is int}
    c.executemany('DELETE FROM tree_gallery WHERE tree=? AND id=?',
                  ((id, previous) for previous in current if previous not in retained))
    for position, image in enumerate(images):
        if type(image) is int and image:
            c.execute('UPDATE tree_gallery SET position=? WHERE tree=? AND id=?', (position,id,image))
        else:
            c.execute('INSERT INTO tree_gallery(tree,position,image) VALUES(?,?,?)',
                      (id,position,legacy_photo if image == 0 else image))
    c.execute('UPDATE trees SET photo=NULL WHERE id=?', (id,))

@app.post('/api/admin/demo')
def create_demo(_=Depends(require_admin)):
    with db(True) as c:
        demo = c.execute("SELECT id FROM trees WHERE status='demo'").fetchone()
        if demo:
            restored = restore_lots(c, [demo['id']])
            return {'id': demo['id'], 'restored': True} if restored else {'id': demo['id']}
        photos = [
            (ROOT / 'assets' / f'demo-nordmann-{view}.jpg').read_bytes()
            for view in ('gesamt', 'zweige', 'seite')
        ]
        id = insert_tree(
            c, 'Nordmanntanne am Waldrand',
            'Etwa 1,80 m hoch und 1,10 m breit. Diese dicht gewachsene Nordmanntanne hat weiche, dunkelgrüne '
            'Nadeln und eine gerade Spitze. Die Galeriebilder zeigen den Baum im Ganzen, seine Zweige aus der '
            'Nähe und eine Seitenansicht. Die Fotos und Angaben sind für diese Demo erstellt.',
            3000, status='demo',
        )
        save_gallery(c, id, None, [], photos)
        audit(c, 'Demo-Los angelegt', id)
        return {'id': id}

@app.post('/api/admin/tree')
async def save_tree(r: Request, _=Depends(require_admin)):
    try:
        payload = await r.json()
    except (ValueError, RecursionError):
        fail(400, 'Ungültige Anfrage.')
    if not isinstance(payload, dict):
        fail(422, 'Ungültige Eingabe.')
    return await run_in_threadpool(save_tree_data, payload)

def save_tree_data(p):
    title=clean(p.get('title'),100); description=clean(p.get('description',''),1000,False); start=amount(p.get('start'))
    location = clean(p['location'], 120, required=False) if 'location' in p else None
    gallery = gallery_data(p) if 'gallery' in p else None
    photo = None if gallery is not None else image_bytes(p.get('photo'))
    with db(True) as c:
        legacy_photo = None
        if p.get('id'):
            id=int(p['id']); t=tree(c,id)
            legacy_photo = t['photo']
            if c.execute('SELECT 1 FROM bids WHERE tree=? LIMIT 1',(id,)).fetchone() and start!=t['start']: fail(409,'Startpreis nach erstem Gebot unveränderlich.')
            if photo:
                cover = c.execute('SELECT id FROM tree_gallery WHERE tree=? ORDER BY position,id LIMIT 1', (id,)).fetchone()
                if cover:
                    c.execute('UPDATE tree_gallery SET image=? WHERE id=?', (photo,cover['id']))
                    photo = None
            c.execute('''UPDATE trees SET title=?,description=?,start=?,photo=COALESCE(?,photo),
                         location=COALESCE(?,location) WHERE id=?''', (title,description,start,photo,location,id))
            audit(c, 'Baum bearbeitet', id)
        else:
            require_running(auction_timing(c), utc_now())
            id = insert_tree(c, title, description, start, photo, location=location or '')
            audit(c, 'Baum angelegt', id)
        if gallery is not None:
            save_gallery(c,id,legacy_photo,*gallery)
        number = c.execute('SELECT lot_number FROM numbered_lots WHERE id=?', (id,)).fetchone()['lot_number']
        return {'id': id, 'lot_number': number}

def prepared_lots(c, include_trashed=False):
    row = c.execute("SELECT value FROM settings WHERE key='prepared_lots'").fetchone()
    if not row:
        return []
    ids = json.loads(row['value'])
    if include_trashed:
        return ids
    trash = {t['tree'] for t in c.execute('SELECT tree FROM trashed_lots')}
    return [id for id in ids if id not in trash]

@app.post('/api/admin/prepare-lots')
def prepare_lots(_=Depends(require_admin)):
    with db(True) as c:
        ids = prepared_lots(c)
        if not ids:
            ids = [insert_tree(c, f'Weihnachtsbaum {number}', '', 1000, status='draft')
                   for number in range(1, PREPARED_LOT_COUNT + 1)]
            c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('prepared_lots',?)", (json.dumps(ids),))
            audit(c, 'Fünf Lose für Flyer vorbereitet')
        return {'ids': ids}

def trash_lots(c, ids, batch=None):
    count = 0
    removed_at = now()
    for id in ids:
        if c.execute('INSERT OR IGNORE INTO trashed_lots VALUES(?,?,?)', (id, removed_at, batch)).rowcount:
            audit(c, 'Los in den Papierkorb verschoben', id)
            count += 1
    return count

def restore_lots(c, ids):
    count = 0
    timing = auction_timing(c)
    closed = timing['closed_at'] or deadline_passed(timing, utc_now())
    for id in ids:
        if c.execute('DELETE FROM trashed_lots WHERE tree=?', (id,)).rowcount:
            if closed:
                c.execute("UPDATE trees SET status='closed' WHERE id=? AND status='open'", (id,))
            audit(c, 'Los wiederhergestellt', id)
            count += 1
    return count

@app.post('/api/admin/tree/{id}/trash')
def trash_tree(id: int, _=Depends(require_admin)):
    with db(True) as c:
        tree(c, id, include_trashed=True)
        return {'removed': trash_lots(c, [id])}

@app.post('/api/admin/tree/{id}/restore')
def restore_tree(id: int, _=Depends(require_admin)):
    with db(True) as c:
        tree(c, id, include_trashed=True)
        return {'restored': restore_lots(c, [id])}

@app.post('/api/admin/prepare-lots/trash')
def trash_preparation(p: dict, _=Depends(require_admin)):
    with db(True) as c:
        ids = prepared_lots(c)
        if not ids:
            return {'removed': 0}
        if p.get('ids') != ids:
            fail(409, 'Die vorbereiteten Lose haben sich geändert. Bitte öffne die Bestätigung erneut.')
        return {'removed': trash_lots(c, ids, secrets.token_hex(16))}

@app.post('/api/admin/prepare-lots/restore')
def restore_preparation(p: dict, _=Depends(require_admin)):
    batch = clean(p.get('batch'), 32)
    with db(True) as c:
        ids = [row['tree'] for row in c.execute('SELECT tree FROM trashed_lots WHERE batch=?', (batch,))]
        return {'restored': restore_lots(c, ids)}

@app.post('/api/admin/trash/purge')
def purge_trash(p: dict, _=Depends(require_admin)):
    ids = p.get('ids')
    if not isinstance(ids, list) or not ids or any(type(id) is not int or not 1 <= id < 2**63 for id in ids):
        fail(400, 'Bitte wähle Lose aus dem Papierkorb.')
    with db(True) as c:
        deleted = set()
        for id in set(ids):
            if not c.execute('DELETE FROM trashed_lots WHERE tree=?', (id,)).rowcount:
                if c.execute('SELECT 1 FROM trees WHERE id=?', (id,)).fetchone():
                    fail(409, 'Ein bestätigtes Los ist wieder aktiv. Bitte öffne den Papierkorb erneut.')
                continue
            c.execute('DELETE FROM tree_gallery WHERE tree=?', (id,))
            c.execute('DELETE FROM bids WHERE tree=?', (id,))
            c.execute('DELETE FROM audit WHERE tree=?', (id,))
            c.execute('DELETE FROM trees WHERE id=?', (id,))
            deleted.add(id)
        if deleted:
            prepared = prepared_lots(c, include_trashed=True)
            remaining = [id for id in prepared if id not in deleted]
            if remaining != prepared:
                c.execute("UPDATE settings SET value=? WHERE key='prepared_lots'", (json.dumps(remaining),))
            audit(c, 'Papierkorb endgültig gelöscht', detail=f'{len(deleted)} Lose')
        return {'deleted': len(deleted)}

def bid_contact(payload):
    phone = clean(payload.get('phone', ''), 40, required=False)
    email = clean(payload.get('email', ''), 254, required=False)
    if bool(phone) == bool(email):
        fail(400, 'Bitte genau einen Kontaktweg angeben: Telefonnummer oder E-Mail-Adresse.')
    if phone and (not re.fullmatch(r'[+0-9 ()/.-]{6,40}', phone) or len(re.sub(r'\D', '', phone)) < 6):
        fail(400, 'Bitte eine gültige Telefonnummer eingeben.')
    if email:
        local, _, domain = email.partition('@')
        atom = r"[a-zA-Z0-9!#$%&'*+/=?^_`{|}~-]+"
        label = r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?'
        if (len(local) > 64 or not re.fullmatch(rf'{atom}(?:\.{atom})*', local)
                or not re.fullmatch(rf'{label}(?:\.{label})+', domain)):
            fail(400, 'Bitte eine gültige E-Mail-Adresse eingeben.')
    return phone, email

def add_bid(c,id,p,source):
    t=tree(c,id,include_trashed=True)
    name = clean(p.get('name'), 100)
    phone, email = bid_contact(p)
    a = amount(p.get('amount'))
    rid = clean(p.get('request_id'), 80)
    if len(name) < 2: fail(400, 'Bitte einen gültigen Namen eingeben.')
    if p.get('consent') is not True: fail(400,'Verbindlichkeit muss bestätigt werden.')
    old=c.execute('SELECT * FROM bids WHERE request_id=?',(rid,)).fetchone()
    if old:
        if (old['tree'],old['name'],old['phone'],old['email'],old['amount'],old['source'])!=(id,name,phone,email,a,source): fail(409,'Anfrage-ID bereits verwendet.')
        return {'id':old['id'],'amount':old['amount'],'void':bool(old['void'])}
    if t['trashed']: fail(404,'Baum nicht gefunden.')
    if t['status']!='open' or (source=='online' and paused(c)): fail(409,'Auktion ist geschlossen oder pausiert.')
    w=winner(c,id); minimum=w['amount']+100 if w else t['start']
    if a<minimum: fail(409,f'Gebot zu niedrig. Mindestgebot: {minimum/100:.2f} €'.replace('.',','))
    timing = auction_timing(c)
    received_at = utc_now()
    require_running(timing, received_at)
    bid = c.execute('INSERT INTO bids(tree,name,phone,email,amount,source,created,consent,request_id) VALUES(?,?,?,?,?,?,?,?,?)',
                    (id,name,phone,email,a,source,received_at.isoformat(),TERMS,rid)).lastrowid
    audit(c,'Gebot '+source,id,str(bid)); return {'id':bid,'amount':a,'void':False}

def accept_bid(id, payload, source):
    with db(True, notify=False) as c:
        result = add_bid(c, id, payload, source)
        changed = c.total_changes > 0
    if changed:
        notify_views()
    return result

async def queue_bid(id, payload, source):
    busy = 'Gerade gehen viele Gebote ein. Bitte versuche es gleich erneut.'
    online = source == 'online'
    if online and not online_bid_slots.acquire(blocking=False):
        raise HTTPException(503, busy, headers={'Retry-After': '1'})
    if not bid_slots.acquire(blocking=False):
        if online:
            online_bid_slots.release()
        raise HTTPException(503, busy, headers={'Retry-After': '1'})

    def release(_):
        bid_slots.release()
        if online:
            online_bid_slots.release()

    try:
        pending = bid_queue.submit(accept_bid, id, payload, source)
    except BaseException:
        release(None)
        raise
    pending.add_done_callback(release)
    return await asyncio.wrap_future(pending)

@app.post('/api/bid/{id}')
async def bid(id: int, p: dict, r: Request):
    cap = int(os.environ.get('BIDS_PER_IP_MINUTE', '60'))
    bid_limit.check(client_key(r), cap, 'Zu viele Gebote. Bitte kurz warten.')
    return await queue_bid(id, p, 'online')

@app.post('/api/admin/bid/{id}')
async def manual(id: int, p: dict, _=Depends(auth)):
    return await queue_bid(id, p, 'analog')
@app.post('/api/admin/void/{id}')
def void(id:int,p:dict,_=Depends(require_admin)):
    reason=clean(p.get('reason'),300)
    with db(True) as c:
        require_running(auction_timing(c), utc_now())
        b=c.execute('SELECT * FROM bids WHERE id=?',(id,)).fetchone()
        if not b or b['void']: fail(409,'Gebot fehlt oder bereits storniert.')
        if tree(c,b['tree'])['status']!='open': fail(409,'Geschlossene Auktion zuerst wieder öffnen.')
        c.execute('UPDATE bids SET void=1,reason=? WHERE id=?',(reason,id)); audit(c,'Gebot storniert',b['tree'],str(id)+': '+reason)
        if p.get('replacement') is not None:
            add_bid(c,b['tree'],p['replacement'],'analog')
    return {'ok':True}
@app.post('/api/admin/status/{id}')
def status(id:int,p:dict,_=Depends(require_admin)):
    action=p.get('action')
    if action not in ('open', 'closed', 'publish'): fail(400,'Ungültiger Status')
    with db(True) as c:
        timing = auction_timing(c)
        require_running(timing, utc_now())
        t=tree(c,id)
        if action == 'publish':
            if t['status'] not in ('demo', 'draft'):
                fail(409, 'Dieses Los ist bereits veröffentlicht.')
            c.execute("UPDATE trees SET status='open' WHERE id=?", (id,))
            audit(c, 'Demo-Los veröffentlicht' if t['status'] == 'demo' else 'Entwurf veröffentlicht', id)
            return {'ok': True}
        if t['status'] in ('demo', 'draft'):
            fail(409, 'Dieses Los kann erst nach der Veröffentlichung geöffnet oder beendet werden.')
        if timing['closes_at']:
            fail(409, 'Die Lose werden zum gemeinsamen Auktionsende geschlossen.')
        if action=='closed' and 'expected_winner' not in p: fail(400,'Aktuellen Zuschlag bestätigen.')
        w=winner(c,id)
        if action=='closed' and p['expected_winner']!=(w['id'] if w else None): fail(409,'Neues Gebot eingegangen! Bitte aktuellen Zuschlag erneut prüfen.')
        c.execute('UPDATE trees SET status=? WHERE id=?',(action,id)); audit(c,'Zuschlag/Ende' if action=='closed' else 'Wieder geöffnet',id,str(w['id']) if w else 'kein Gebot')
    return {'ok':True}
@app.post('/api/admin/pause')
def pause(p:dict,_=Depends(require_admin)):
    if type(p.get('paused')) is not bool: fail(400,'Ungültiger Status')
    with db(True) as c:
        require_running(auction_timing(c), utc_now())
        c.execute("UPDATE settings SET value=? WHERE key='paused'",('1' if p['paused'] else '0',))
        audit(c,'Online pausiert' if p['paused'] else 'Online freigegeben')
    return {'ok':True}
@app.get('/api/admin/export')
def export(_=Depends(require_admin)):
    import csv
    s=io.StringIO(); w=csv.writer(s,delimiter=';'); w.writerow(['Los','Baum','Status','Name','Telefon','EUR','Quelle','Zeit','E-Mail'])
    def safe(v):
        text = str(v)
        if text.startswith(('\t', '\r', '\n')) or normalize('NFKC', text).lstrip().startswith(('=', '+', '-', '@')):
            return "'" + text
        return text
    close_due_auction()
    with db() as c:
        c.execute('BEGIN')
        for t in c.execute("""
            SELECT id,lot_number,title,status FROM numbered_lots
            WHERE status='closed' AND id NOT IN (SELECT tree FROM trashed_lots) ORDER BY id
        """):
            b = winner(c, t['id'])
            if b:
                w.writerow([t['lot_number'], safe(t['title']), t['status'], safe(b['name']), safe(b['phone']),
                            f"{b['amount']/100:.2f}".replace('.', ','), b['source'], b['created'], safe(b['email'])])
    return Response('\ufeff'+s.getvalue(),media_type='text/csv',headers={'Content-Disposition':'attachment; filename="zuschlaege.csv"'})
