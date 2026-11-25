"""Readable local exports from saved transcripts; never calls an AI service."""
import asyncio
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import quote

from report_documents import display_time, docx_bytes


def safe_name(value):
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f\ud800-\udfff\ufffe\uffff]', '_', str(value or '直播间'))
    value = value.strip('. ')[:60] or '直播间'
    if value.split('.')[0].upper() in {'CON', 'PRN', 'AUX', 'NUL', *{f'{p}{i}' for p in ('COM', 'LPT') for i in range(1, 10)}}:
        value = '_' + value
    return value


def export_name(name, stamp, label, extension):
    try:
        moment = datetime.fromisoformat(stamp).astimezone()
        date = moment.strftime('%Y-%m-%d_%H-%M-%S')
    except (TypeError, ValueError):
        date = safe_name(stamp or '未记录日期')
    return f'{safe_name(name)}_{date}_{label}.{extension}'


def attachment(filename):
    extension = Path(filename).suffix
    return f'attachment; filename="live-export{extension}"; filename*=UTF-8\'\'{quote(filename, safe="")}'


def merge_product_markers(db, room_id, rows, broadcast_ids=None):
    """Merge listing events into transcript rows without changing stored speech."""
    timeline = [dict(row, kind='speech') for row in rows]
    ids = list(dict.fromkeys(broadcast_ids or [row.get('broadcast_id') for row in timeline if row.get('broadcast_id')]))
    for offset in range(0, len(ids), 500):
        batch = ids[offset:offset + 500]
        if not batch:
            continue
        placeholders = ','.join('?' for _ in batch)
        products = db.execute(
            'SELECT broadcast_id,product_id,name,price,image_url,first_seen,listed_at FROM live_products '
            f'WHERE room_id=? AND broadcast_id IN ({placeholders})', [room_id, *batch]).fetchall()
        for product in products:
            stamp = product['listed_at'] or product['first_seen']
            timeline.append({
                'kind': 'product', 'captured_at': stamp, 'status': 'product',
                'product_name': product['name'] or '未命名商品', 'price': product['price'] or '',
                'product_id': product['product_id'], 'image_url': product['image_url'] or '',
            })

    def sort_key(row):
        stamp = row.get('captured_at') or ''
        try:
            moment = datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp()
        except (TypeError, ValueError, OSError):
            moment = float('inf')
        return moment, 0 if row.get('kind') == 'product' else 1, str(row.get('id') or row.get('product_id') or '')

    return sorted(timeline, key=sort_key)


async def fetch_product_images(rows):
    products = [row for row in rows if row.get('kind') == 'product' and row.get('image_url')]
    if not products:
        return {}
    from product_export import fetch_images
    from products import safe_image_url
    return await fetch_images(products, safe_image_url)


def transcript_blocks(name, rows, scope='本场直播', images=None):
    content = [('h1', f'{name or "直播间"} · 直播话术'), ('meta', '范围：' + scope),
               ('note', '自动语音转写草稿。时间为本机采音时间；数字、姓名及专有名词请复核。未识别或未完成的片段如实标注。')]
    missing = {'silent': '[该段未检测到人声]', 'pending': '[等待转写]', 'processing': '[正在转写]',
               'deferred': '[已移出实时队列，空闲时继续识别；音频保留]',
               'error': '[该段转写失败，原音频保留，未补写文本]'}
    for row in rows:
        content.append(('h3', display_time(row.get('captured_at'))))
        if row.get('kind') == 'product':
            content.append(('meta', '商品上架'))
            picture = (images or {}).get(row.get('image_url'))
            if picture:
                content.append(('image', {'data': picture[0], 'width': picture[1], 'height': picture[2], 'description': row.get('product_name') or '商品图片'}))
            content.append(('p', '商品：' + str(row.get('product_name') or '未命名商品')))
            if row.get('price'):
                content.append(('p', '价格：' + str(row['price'])))
            continue
        content.append(('p', row.get('text') or '' if row.get('status') == 'done' else missing.get(row.get('status'), '[未完成]')))
    # All sources, including manually typed account names, must be XML-safe.
    return [(kind, text if kind == 'image' else re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]', '', str(text))) for kind, text in content]


async def transcript_blocks_with_images(name, rows, scope='本场直播'):
    images = await fetch_product_images(rows)
    return transcript_blocks(name, rows, scope, images)


def archive_transcript(archive, sid):
    record = archive.get(sid)
    members = archive.member_ids(sid)
    marks = ','.join('?' for _ in members)
    rows = [dict(r) for r in archive.db.execute(
        f'SELECT id,broadcast_id,captured_at,status,text FROM speech_chunks WHERE broadcast_id IN ({marks}) ORDER BY julianday(captured_at),id', members)]
    rows = merge_product_markers(archive.db, record['room_id'], rows, members)
    scope = f'{display_time(record["first_seen"])} 至 {display_time(record.get("ended_at") or record["last_seen"])}'
    return record, rows, transcript_blocks(record.get('name'), rows, scope)


def write_unique(folder, filename, payload):
    """Exclusive creation: preserve earlier documents, even for duplicate names."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    original = Path(filename)
    for i in range(10000):
        target = folder / (filename if i == 0 else f'{original.stem}_{i + 1}{original.suffix}')
        try:
            with target.open('xb') as output:
                output.write(payload)
            return target
        except FileExistsError:
            continue
    raise ValueError('同名导出文件过多，请另选保存目录')


class TranscriptExporter:
    def __init__(self, app, store, archive):
        self.app, self.store, self.archive = app, store, archive
        self.since = store.setting('transcript_auto_since')
        if not self.since:
            self.since = datetime.now().astimezone().isoformat(timespec='seconds')
            store.set_setting('transcript_auto_since', self.since)
        self.retry_at = {}

    async def save(self, sid):
        from archive_delete import track_artifact
        record = self.archive.get(sid)
        if record['state'] != 'ended' or record.get('legacy') or not record.get('ended_at'):
            return
        if datetime.fromisoformat(record['ended_at']) < datetime.fromisoformat(self.since):
            return
        record, rows, _ = archive_transcript(self.archive, sid)
        if not rows or any(r['status'] in ('pending', 'processing', 'deferred') for r in rows):
            return
        # Register the export as busy before yielding, so deletion cannot race it.
        busy = self.app['archive_exports']
        busy[sid] = busy.get(sid, 0) + 1
        try:
            scope = f'{display_time(record["first_seen"])} 至 {display_time(record.get("ended_at") or record["last_seen"])}'
            content = await transcript_blocks_with_images(record.get('name'), rows, scope)
            digest_content = [(kind, text) for kind, text in content if kind != 'image']
            digest = hashlib.sha256(json.dumps(digest_content, ensure_ascii=False).encode()).hexdigest()
            kind = 'transcript_auto:' + digest
            if self.store.db.execute('SELECT 1 FROM archive_artifacts WHERE broadcast_id=? AND kind=?', (sid, kind)).fetchone():
                return
            filename = export_name(record.get('name'), record['first_seen'], '话术', 'docx')
            # DOCX assembly can be expensive for long broadcasts. Keep both
            # serialization and disk I/O off aiohttp's event loop so health
            # and state requests remain responsive during auto-export.
            def write_document():
                return write_unique(
                    self.store.data_dir / 'exports' / '话术',
                    filename,
                    docx_bytes(content),
                )
            path = await asyncio.to_thread(write_document)
            track_artifact(self.store, sid, path, kind)
        finally:
            busy[sid] -= 1
            if not busy[sid]:
                busy.pop(sid)
