"""Read-only chat capture from the normal live page's own WebSocket.

No private connection, request signature, cookie export or message sending.
Wire field reference: saermart/DouyinLiveWebFetcher protobuf/douyin.proto.
Only the small set of chat fields below is interpreted; unknown fields are skipped.
"""
from __future__ import annotations

import asyncio
import contextlib
import csv
import io
import json
import time
import uuid
import zlib
from datetime import datetime, timezone
from urllib.parse import urlsplit

from aiohttp import web

import hub  # LiveScope：事件总线

MAX_FRAME = 2_000_000


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def fields(data):
    """Bounded protobuf wire reader, not a schema generator or recursive decoder."""
    if not isinstance(data, bytes) or len(data) > MAX_FRAME:
        raise ValueError('invalid frame size')
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos >= len(data):
                raise ValueError('truncated varint')
            b = data[pos]
            pos += 1
            value |= (b & 127) << shift
            if b < 128:
                return value
        raise ValueError('oversized varint')

    result = {}
    count = 0
    while pos < len(data):
        tag = varint()
        number, wire = tag >> 3, tag & 7
        count += 1
        if not number or count > 20000:
            raise ValueError('invalid fields')
        if wire == 0:
            value = varint()
        elif wire in (1, 2, 5):
            length = varint() if wire == 2 else 8 if wire == 1 else 4
            if length > len(data) - pos:
                raise ValueError('truncated field')
            value = data[pos:pos + length]
            pos += length
        else:
            raise ValueError('unsupported wire type')
        result.setdefault(number, []).append(value)
    return result


def first(obj, key, default=b''):
    return obj.get(key, [default])[0]


def text(value):
    return value.decode('utf-8', errors='strict') if isinstance(value, bytes) else ''


def decode_frame(data):
    """Return regular chat only. Room and message IDs are required for safe attribution."""
    frame = fields(data)
    payload = first(frame, 8)
    if not isinstance(payload, bytes) or not payload:
        return []
    if payload.startswith(b'\x1f\x8b') or first(frame, 6) == b'gzip':
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        payload = decoder.decompress(payload, MAX_FRAME + 1)
        if len(payload) > MAX_FRAME or decoder.unconsumed_tail or not decoder.eof:
            raise ValueError('invalid or oversized gzip')
    return decode_response(payload)


def decode_response(payload):
    """The page may use normal HTTP polling instead of a WebSocket push frame."""
    response = fields(payload)
    chats = []
    for raw in response.get(1, []):
        message = fields(raw)
        if first(message, 1) != b'WebcastChatMessage':
            continue
        chat = fields(first(message, 2))
        # Sender-only/review messages must not be presented as public comments.
        if first(chat, 4, 0) or first(chat, 16, 0):
            continue
        common = fields(first(chat, 1))
        user = fields(first(chat, 2))
        content = text(first(chat, 3)).strip()
        msg_id = first(common, 2, 0) or first(message, 3, 0)
        room_id = first(common, 3, 0)
        if not content or len(content) > 10000 or type(msg_id) is not int or type(room_id) is not int or not msg_id or not room_id:
            continue
        stamp = first(common, 4, 0)
        sent_at = None
        if type(stamp) is int and 946684800 <= stamp <= 4102444800:
            sent_at = datetime.fromtimestamp(stamp, timezone.utc).isoformat()
        chats.append({'message_id': str(msg_id), 'platform_room_id': str(room_id),
                      'nickname': text(first(user, 3))[:200], 'content': content,
                      'sent_at': sent_at})
    return chats


def migrate(db):
    if 'chat_enabled' not in {r[1] for r in db.execute('PRAGMA table_info(rooms)')}:
        db.execute('ALTER TABLE rooms ADD COLUMN chat_enabled INTEGER NOT NULL DEFAULT 0')
    db.executescript('''
      CREATE TABLE IF NOT EXISTS chat_messages (
        id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL,
        broadcast_id TEXT, connection_id TEXT NOT NULL, message_id TEXT NOT NULL,
        platform_room_id TEXT NOT NULL, captured_at TEXT NOT NULL, sent_at TEXT,
        nickname TEXT NOT NULL, content TEXT NOT NULL,
        UNIQUE(room_id, platform_room_id, message_id));
      CREATE INDEX IF NOT EXISTS chat_room_id ON chat_messages(room_id,id);
      CREATE INDEX IF NOT EXISTS chat_broadcast_id ON chat_messages(broadcast_id,id);
      CREATE TABLE IF NOT EXISTS chat_connections (
        id TEXT PRIMARY KEY, room_id TEXT NOT NULL, broadcast_id TEXT,
        started_at TEXT NOT NULL, ended_at TEXT, state TEXT NOT NULL,
        reason TEXT, dropped INTEGER NOT NULL DEFAULT 0);
    ''')
    db.commit()


class ChatService:
    def __init__(self, store, collector, archive):
        self.store, self.collector, self.archive = store, collector, archive
        self.task = None
        self.workers = {}
        self.states = {}
        self.reconcile_lock = asyncio.Lock()
        self.store.db.execute("UPDATE chat_connections SET ended_at=?,state='interrupted',reason='服务中断；此段结束时间为恢复检测时间，空白不能补采' WHERE ended_at IS NULL", (now(),))
        self.store.db.commit()

    def enabled(self, rid):
        room = self.store.get(rid)
        return bool(room and room.get('chat_enabled'))

    def retry_delay(self, rid, floor=60):
        """非直播状态的重连间隔跟随房间采集间隔，避免每 60 秒重复加载直播页。"""
        room = self.store.get(rid) or {}
        try:
            interval = int(room.get('interval_seconds') or 0)
        except (TypeError, ValueError):
            interval = 0
        return max(floor, interval) if interval else floor

    def status(self, rid, panel=None):
        state = self.states.get(rid, {'state': 'starting', 'detail': '等待启动弹幕页面'})
        if not self.enabled(rid):
            state = {'state': 'stopped', 'detail': '弹幕监控已关闭，历史仍保留'}
        from history_controls import panel_filter
        history_where, history_args = panel_filter(self.store, rid, 'chat_messages', history=True)
        total = self.store.db.execute('SELECT COUNT(*) FROM chat_messages WHERE '+history_where, history_args).fetchone()[0]
        where, args = panel_filter(self.store, rid, 'chat_messages', panel=panel)
        panel_total = total if where == history_where and args == history_args else self.store.db.execute(
            'SELECT COUNT(*) FROM chat_messages WHERE '+where, args).fetchone()[0]
        return dict(state, enabled=self.enabled(rid), total=total, panel_total=panel_total)

    def save(self, rid, sid, cid, expected_room, messages):
        # Recheck immediately before committing: late frames cannot cross pause/delete.
        if not self.enabled(rid):
            return 0
        rows = [(rid, sid, cid, m['message_id'], m['platform_room_id'], m.get('captured_at') or now(),
                 m.get('sent_at'), m['nickname'], m['content']) for m in messages
                if m['platform_room_id'] == str(expected_room)]
        before = self.store.db.total_changes
        self.store.db.executemany('''INSERT OR IGNORE INTO chat_messages
          (room_id,broadcast_id,connection_id,message_id,platform_room_id,captured_at,sent_at,nickname,content)
          VALUES(?,?,?,?,?,?,?,?,?)''', rows)
        self.store.db.commit()
        for m in rows:  # LiveScope：推入事件总线（message_id 仅用于去重）
            hub.publish_chat(rid, m[7], m[8], m[6], m[3])
        return self.store.db.total_changes - before

    async def reconcile(self):
        async with self.reconcile_lock:
            await self._reconcile()

    async def _reconcile(self):
        wanted = {r['id'] for r in self.store.rooms() if r.get('chat_enabled')}
        for rid in list(self.workers):
            task = self.workers[rid]
            if rid not in wanted or task.done():
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
                del self.workers[rid]
        for rid in wanted - self.workers.keys():
            self.workers[rid] = asyncio.create_task(self.watch(rid))

    async def run(self):
        while True:
            await self.reconcile()
            await asyncio.sleep(1)

    async def close(self):
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        for task in self.workers.values():
            task.cancel()
        await asyncio.gather(*self.workers.values(), return_exceptions=True)
        self.workers.clear()

    async def watch(self, rid):
        while self.enabled(rid):
            try:
                delay = await self.listen(rid)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # Exception text can include signed URLs. Only retain the type.
                self.states[rid] = {'state': 'error', 'detail': '弹幕页面连接失败，60秒后自动重试', 'error_type': type(exc).__name__}
                delay = 60
            await asyncio.sleep(delay)

    async def listen(self, rid):
        from collector import extract_snapshot, decode_page_json
        room = self.store.get(rid)
        page = None
        cid = uuid.uuid4().hex
        queue = asyncio.Queue(maxsize=512)
        channel = {'last_frame': 0.0, 'opened': False, 'closed': False, 'dropped': 0, 'decode_errors': 0,
                   'empty_responses': 0, 'http_blocked': None}
        response_tasks = set()
        self.states[rid] = {'state': 'connecting', 'detail': '正在打开弹幕页面'}
        self.store.db.execute('INSERT INTO chat_connections(id,room_id,started_at,state) VALUES(?,?,?,?)', (cid, rid, now(), 'connecting'))
        self.store.db.commit()

        def enqueue(messages):
            stamp = now()
            for m in messages:
                m['captured_at'] = stamp
                try:
                    queue.put_nowait(m)
                except asyncio.QueueFull:
                    channel['dropped'] += 1

        async def http_response(response):
            parsed = urlsplit(response.url)
            host = (parsed.hostname or '').lower()
            if not (host == 'douyin.com' or host.endswith('.douyin.com')) or parsed.path != '/webcast/im/fetch/':
                return
            if response.status in (401, 403, 429):
                channel['http_blocked'] = response.status
                return
            if response.status != 200:
                return
            try:
                size = response.headers.get('content-length')
                if size and int(size) > MAX_FRAME:
                    raise ValueError('oversized HTTP response')
                data = await asyncio.wait_for(response.body(), 5)
                if not data:
                    channel['empty_responses'] += 1
                    return
                enqueue(decode_response(data))
                channel['last_frame'] = time.monotonic()
            except (ValueError, TypeError, UnicodeError, zlib.error):
                channel['decode_errors'] += 1
            except Exception:
                # Network/navigation teardown; let connection liveness handle it.
                return

        def on_response(response):
            # Avoid spawning tasks for images/scripts/video requests.
            if urlsplit(response.url).path != '/webcast/im/fetch/':
                return
            if len(response_tasks) >= 4:
                channel['dropped'] += 1
                return
            task = asyncio.create_task(http_response(response))
            response_tasks.add(task)
            task.add_done_callback(response_tasks.discard)

        def socket_opened(ws):
            host = (urlsplit(ws.url).hostname or '').lower()
            if not (host == 'douyin.com' or host.endswith('.douyin.com')):
                return
            if '/webcast/im/' not in urlsplit(ws.url).path:
                return
            channel.update(opened=True, closed=False)

            def receive(data):
                channel['last_frame'] = time.monotonic()
                if not isinstance(data, bytes):
                    return
                try:
                    messages = decode_frame(data)
                except (ValueError, TypeError, UnicodeError, zlib.error):
                    channel['decode_errors'] += 1
                    return
                enqueue(messages)
            ws.on('framereceived', receive)
            ws.on('close', lambda: channel.update(closed=True))
            ws.on('socketerror', lambda _: channel.update(closed=True))

        try:
            async with asyncio.timeout(60):
                async with self.collector._lock:
                    context = await self.collector._ensure_context()
                    page = await context.new_page()
                    if hasattr(self.collector, '_active_pages'):
                        self.collector._active_pages.add(page)
                page.on('websocket', socket_opened)
                page.on('response', on_response)
                await page.route('**/*', self.collector._guard_route)
                snap, next_url = await self.collector._read_page(page, room['url'])
                if next_url and snap.get('status') != 'offline':
                    snap, _ = await self.collector._read_page(page, next_url)
            if snap.get('status') != 'live' or not snap.get('room_id') or urlsplit(page.url).hostname != 'live.douyin.com':
                state = 'offline' if snap.get('status') == 'offline' else 'blocked' if snap.get('status') == 'blocked' else 'unavailable'
                delay = self.retry_delay(rid)
                self.states[rid] = {'state': state, 'detail': snap.get('error') or (f'主播未开播，{delay}秒后再检查' if state == 'offline' else f'未取得可确认的直播间与弹幕连接，{delay}秒后重试')}
                return delay
            if not self.enabled(rid):
                return 1
            expected_room = str(snap['room_id'])
            sid = self.archive.on_observation(room, snap)
            self.store.db.execute('UPDATE chat_connections SET broadcast_id=?,state=? WHERE id=?', (sid, 'connected', cid))
            self.store.db.commit()
            began = last_check = time.monotonic()
            if hasattr(self.collector, '_chat_pages'):
                self.collector._chat_pages.add(page)
            last_message = None
            while self.enabled(rid):
                if page.is_closed():
                    raise RuntimeError('page closed')
                if time.monotonic() - last_check >= 30:
                    visible = await asyncio.wait_for(page.evaluate("() => ({text:document.body?.innerText||'',scripts:[...document.scripts].map(e=>e.textContent||'').filter(t=>/roomStore|roomInfo|room_info|room_data|live_status|RENDER_DATA/.test(t)).slice(0,80)})"), 10)
                    check = extract_snapshot([('douyin-page-state', v) for v in decode_page_json(visible['scripts'])], visible['text'], page.url)
                    if check.get('status') == 'offline':
                        self.archive.on_observation(room, check)
                        delay = self.retry_delay(rid)
                        self.states[rid] = {'state': 'offline', 'detail': f'页面确认直播已结束，{delay}秒后再检查'}
                        return delay
                    if check.get('status') == 'blocked':
                        self.states[rid] = {'state': 'blocked', 'detail': check.get('error') or '需要人工登录或验证'}
                        return self.retry_delay(rid)
                    if check.get('room_id') and str(check['room_id']) != expected_room:
                        self.states[rid] = {'state': 'reconnecting', 'detail': '直播场次发生变化，重新确认后继续'}
                        return 5
                    current = self.archive.current(rid)
                    if not current or current['id'] != sid:
                        self.states[rid] = {'state': 'reconnecting', 'detail': '档案场次已变化，重新建立弹幕连接'}
                        return 5
                    if check.get('status') == 'live':
                        self.archive.on_observation(room, check)
                    last_check = time.monotonic()
                batch = []
                while not queue.empty() and len(batch) < 250:
                    batch.append(queue.get_nowait())
                if batch and self.save(rid, sid, cid, expected_room, batch):
                    last_message = now()
                if channel['http_blocked']:
                    delay = self.retry_delay(rid)
                    self.states[rid] = {'state': 'blocked', 'detail': f"平台限制弹幕访问（HTTP {channel['http_blocked']}），请点击登录抖音人工检查；{delay}秒后重试"}
                    return delay
                if channel['empty_responses'] >= 2 and not last_message and not channel['last_frame'] and time.monotonic() - began >= 60:
                    setup_done = self.store.setting('douyin_login_setup') == 'complete'
                    delay = self.retry_delay(rid)
                    self.states[rid] = {'state': 'unavailable' if setup_done else 'login_required', 'detail': f'已经完成登录设置，但当前连接持续未返回弹幕，需要继续排查连接；不要求重复扫码，{delay}秒后重试。' if setup_done else f'直播页面持续60秒未返回弹幕，请打开登录设置完成登录后验证采集；{delay}秒后再检查，不自动弹浏览器。'}
                    return delay
                quiet = time.monotonic() - (channel['last_frame'] or began)
                if channel['closed'] or quiet > 120:
                    self.states[rid] = {'state': 'reconnecting', 'detail': '弹幕连接中断或120秒未收到连接数据，60秒后重连；空白不能补采'}
                    return 60
                self.states[rid] = {
                    'state': 'receiving' if last_message else 'waiting',
                    'detail': '已收到并保存弹幕' if last_message else '页面已打开，等待可识别弹幕；暂不能确认采集成功',
                    'last_message': last_message, 'last_frame_seconds_ago': round(quiet, 1),
                    'dropped': channel['dropped'], 'decode_errors': channel['decode_errors'],
                    'empty_responses': channel['empty_responses'],
                    'broadcast_id': sid,
                }
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            self.states[rid] = {'state': 'stopped', 'detail': '已暂停弹幕或服务正在退出，期间弹幕不能补采'}
            raise
        except Exception:
            self.states[rid] = {'state': 'error', 'detail': '连接异常，等待重试；此处可能存在漏采'}
            raise
        finally:
            if page is not None:
                if hasattr(self.collector, '_active_pages'):
                    self.collector._active_pages.discard(page)
                if hasattr(self.collector, '_chat_pages'):
                    self.collector._chat_pages.discard(page)
                page.remove_listener('response', on_response)
                with contextlib.suppress(Exception):
                    await asyncio.wait_for(page.close(), 5)
            pending = list(response_tasks)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            state = self.states.get(rid, {})
            if not self.enabled(rid):
                state = {'state': 'stopped', 'detail': '弹幕监控已关闭；连接结束，历史保留'}
            self.store.db.execute('UPDATE chat_connections SET ended_at=?,state=?,reason=?,dropped=? WHERE id=?',
                                  (now(), state.get('state', 'closed'), state.get('detail', '连接结束'), channel['dropped'], cid))
            self.store.db.commit()


def register_chat(app, store, collector, archive):
    service = ChatService(store, collector, archive)
    app['chat'] = service

    def filters(request):
        rid = request.match_info['rid']
        if not store.db.execute('SELECT 1 FROM rooms WHERE id=?', (rid,)).fetchone():
            raise KeyError(rid)
        query = request.query.get('q', '').strip()
        sid = request.query.get('broadcast_id', '')
        if len(query) > 100 or len(sid) > 80:
            raise ValueError('搜索词最多100字，场次编号最多80字')
        from history_controls import panel_filter
        where, args = panel_filter(store, rid, 'chat_messages', history=request.query.get('scope') == 'history', panel=request.query.get('panel'))
        if query:
            where += ' AND (instr(content,?)>0 OR instr(nickname,?)>0)'
            args += [query, query]
        if sid:
            where += ' AND broadcast_id=?'
            args.append(sid)
        return rid, where, args

    async def rooms(request):
        items = []
        for row in store.db.execute('SELECT id,name,url,latest,deleted,chat_enabled FROM rooms ORDER BY created_at').fetchall():
            row = dict(row)
            row['name'] = row['name'] or json.loads(row.pop('latest') or '{}').get('nickname') or '未命名直播间'
            row.pop('latest', None)
            row['status'] = service.status(row['id'])
            items.append(row)
        return web.json_response({'items': items})

    async def toggle(request):
        rid = request.match_info['rid']
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {'enabled'} or type(body['enabled']) is not bool:
            raise ValueError('弹幕开关必须为开启或关闭')
        store.update(rid, {'chat_enabled': body['enabled']})
        if service.task:
            await service.reconcile()
        return web.json_response(service.status(rid))

    async def history(request):
        rid, where, args = filters(request)
        before = int(request.query.get('before', '0'))
        if not 0 <= before <= 9223372036854775807:
            raise ValueError('分页编号无效')
        if before:
            where += ' AND id<?'
            args.append(before)
        rows = [dict(r) for r in store.db.execute(f'SELECT * FROM chat_messages WHERE {where} ORDER BY id DESC LIMIT 201', args)]
        has_more = len(rows) > 200
        rows = rows[:200]
        connections = [dict(r) for r in store.db.execute('SELECT * FROM chat_connections WHERE room_id=? ORDER BY started_at DESC LIMIT 10', (rid,))]
        sessions = [dict(r) for r in store.db.execute('SELECT b.id,b.first_seen,b.name,COUNT(c.id) AS count FROM broadcasts b JOIN chat_messages c ON c.broadcast_id=b.id WHERE c.room_id=? AND b.deleted_at IS NULL GROUP BY b.id ORDER BY b.first_seen DESC LIMIT 200', (rid,))]
        return web.json_response({'items': rows, 'has_more': has_more, 'next_before': rows[-1]['id'] if has_more else None,
                                  'status': service.status(rid, panel=request.query.get('panel')), 'connections': connections, 'sessions': sessions})

    async def export(request):
        rid, where, args = filters(request)
        # Stable snapshot boundary: new arriving messages cannot extend an export forever.
        last_id = store.db.execute('SELECT COALESCE(MAX(id),0) FROM chat_messages').fetchone()[0]
        response = web.StreamResponse(headers={'Content-Type': 'text/csv; charset=utf-8',
                                               'Content-Disposition': f'attachment; filename="chat-{rid}.csv"',
                                               'X-Content-Type-Options': 'nosniff'})
        await response.prepare(request)
        await response.write(b'\xef\xbb\xbf')
        cursor = 0
        header = True
        while True:
            rows = store.db.execute(f'SELECT * FROM chat_messages WHERE {where} AND id>? AND id<=? ORDER BY id LIMIT 500', [*args, cursor, last_id]).fetchall()
            buf = io.StringIO(newline='')
            writer = csv.writer(buf)
            if header:
                writer.writerow(['采集时间(UTC)', '平台时间(UTC)', '昵称', '弹幕内容', '场次编号', '消息编号'])
                header = False
            for row in rows:
                values = [row[k] or '' for k in ['captured_at', 'sent_at', 'nickname', 'content', 'broadcast_id', 'message_id']]
                writer.writerow(["'" + v if v.lstrip().startswith(('=', '+', '-', '@')) or v.startswith(('\t', '\r', '\n')) else v for v in values])
            await response.write(buf.getvalue().encode('utf-8'))
            if len(rows) < 500:
                break
            cursor = rows[-1]['id']
        await response.write_eof()
        return response

    app.router.add_get('/api/chat/rooms', rooms)
    app.router.add_post('/api/rooms/{rid}/chat', toggle)
    app.router.add_get('/api/rooms/{rid}/chat', history)
    app.router.add_get('/api/rooms/{rid}/chat.csv', export)
    return service
