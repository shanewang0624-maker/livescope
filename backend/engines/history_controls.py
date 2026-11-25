"""Per-account panel resets and explicit permanent broadcast removal."""
import json
from datetime import datetime, timedelta, timezone
from aiohttp import web
from storage import transcript_filter


def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds')


def panel_filter(store, rid, table='speech_chunks', day=None, history=False, panel=None):
    if table not in ('speech_chunks', 'chat_messages'):
        raise ValueError('Unknown record type')
    where, params = transcript_filter(rid, day)
    # Trashed broadcasts stay recoverable but are excluded from normal readers.
    where += f' AND NOT EXISTS (SELECT 1 FROM broadcasts b WHERE b.id={table}.broadcast_id AND b.deleted_at IS NOT NULL)'
    if not history:
        reset = parse_panel(panel) if panel is not None else json.loads(store.setting('text_panel_reset:'+rid) or '{}')
        if reset:
            where += ' AND id>? AND julianday(captured_at)>julianday(?)'
            params += [reset['speech_after' if table == 'speech_chunks' else 'chat_after'], reset['at']]
    return where, params


def panel_counts(store, rid, panel=None):
    where, args = panel_filter(store, rid, panel=panel)
    return dict(store.db.execute("SELECT COUNT(*) AS chunks, COALESCE(SUM(status='done'),0) AS done FROM speech_chunks WHERE "+where, args).fetchone())


def parse_panel(value):
    try:
        if not isinstance(value, str) or len(value) > 512:
            raise ValueError()
        reset = json.loads(value)
        if not isinstance(reset, dict): raise ValueError()
        if reset:
            at = datetime.fromisoformat(reset['at'])
            if at.tzinfo is None: raise ValueError()
            for key in ('speech_after', 'chat_after'):
                if type(reset[key]) is not int or not 0 <= reset[key] < 2**63: raise ValueError()
        return reset
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError('当前面板范围无效，请重新打开页面') from None


def panel_boundary(store):
    return {'at': now(),
            'speech_after': store.db.execute('SELECT COALESCE(MAX(id),0) FROM speech_chunks').fetchone()[0],
            'chat_after': store.db.execute('SELECT COALESCE(MAX(id),0) FROM chat_messages').fetchone()[0]}


def register_history(app, store, archive, recorder, speech, monitor, media=None):
    from archive_delete import DeletePlan, migrate_artifacts
    migrate_artifacts(store.db)
    app['archive_exports']={}
    async def prepare_panel(request):
        rid = request.match_info['rid']
        if not store.get(rid): raise KeyError('room')
        # Opening/reloading a reader must not create a new cutoff. Only an
        # explicit clear changes the persisted reading boundary.
        saved = store.setting('text_panel_reset:'+rid)
        reset = parse_panel(saved) if saved else {}
        if not saved:
            broadcast = store.db.execute('SELECT first_seen FROM broadcasts WHERE room_id=? AND deleted_at IS NULL ORDER BY julianday(first_seen) DESC LIMIT 1', (rid,)).fetchone()
            if broadcast:
                start = datetime.fromisoformat(broadcast['first_seen']) - timedelta(milliseconds=1)
                reset = {'at': start.isoformat(), 'speech_after': 0, 'chat_after': 0}
        return web.json_response({'reset': reset}, headers={'Cache-Control':'no-store'})

    async def clear_panel(request):
        rid = request.match_info['rid']
        if not store.get(rid):
            raise KeyError(rid)
        body = await request.json()
        if not isinstance(body, dict) or body.get('confirm') is not True:
            raise ValueError('请确认清空此账号的当前文字面板；历史资料与原文件保留')
        before = panel_counts(store, rid)['chunks']
        where, args = panel_filter(store, rid, 'chat_messages')
        chat_count = store.db.execute('SELECT COUNT(*) FROM chat_messages WHERE '+where, args).fetchone()[0]
        # Time prevents late scans / in-flight ASR of older audio from reappearing.
        reset = {'at': now(),
                 'speech_after': store.db.execute('SELECT COALESCE(MAX(id),0) FROM speech_chunks').fetchone()[0],
                 'chat_after': store.db.execute('SELECT COALESCE(MAX(id),0) FROM chat_messages').fetchone()[0]}
        if body.get('local') is not True:
            store.set_setting('text_panel_reset:'+rid, json.dumps(reset))
        return web.json_response({'cleared': True, 'speech_chunks': before, 'chat_messages': chat_count,
            'reset': reset, 'history_preserved': True, 'message': '当前转写和弹幕面板已清空；历史记录保留，后续新采集内容会继续显示。'})

    def require_idle(ids, sid):
        placeholders = ','.join('?' for _ in ids)
        if any(app['archive_exports'].get(key) for key in [sid,*ids]):
            raise ValueError('本场文件正在导出，请完成后再删除')
        if media and set(ids) & getattr(media,'cleaning',set()):
            raise ValueError('本场录像正在整理，请稍后再删除')
        for record in (dict(store.db.execute('SELECT * FROM broadcasts WHERE id=?',(item,)).fetchone()) for item in ids):
            rid = record['room_id']
            room = store.get(rid) or {}
            current = archive.current(rid)
            if current and current['id'] in ids:
                if room.get('enabled') or room.get('chat_enabled') or rid in getattr(monitor, 'inflight', {}) or getattr(monitor, 'busy', None) == rid:
                    raise ValueError('这场仍在监控，请先暂停该账号及弹幕，待采集收尾后再删除')
                if recorder.status(rid).get('state') in ('recording','connecting') or speech.audio.status(rid).get('state') in ('recording','connecting'):
                    raise ValueError('这场仍在录制或采音，请等任务停止后再删除')
        checks = (
            ('speech_chunks', "status IN ('pending','processing','deferred')"),
            ('media_assets', "state IN ('pending','converting')"),
            ('recording_runs', "closed IN (0,2,3)"),
        )
        for table, condition in checks:
            if store.db.execute(f'SELECT 1 FROM {table} WHERE broadcast_id IN ({placeholders}) AND {condition} LIMIT 1', ids).fetchone():
                raise ValueError('本场还有转写、录制收尾或视频转换任务，完成后再删除')
        # Include reports requested under a grouped legacy archive identifier.
        targets = list(dict.fromkeys([sid, *ids]))
        for item in ids:
            row = dict(store.db.execute('SELECT * FROM broadcasts WHERE id=?',(item,)).fetchone())
            if row['legacy']:
                from archive import dt
                targets.append('history-'+row['room_id']+'-'+dt(row['first_seen']).astimezone().strftime('%Y%m%d'))
        marks = ','.join('?' for _ in targets)
        for table, condition in (('llm_analysis_jobs', "status='running'"),
                                  ('clips', "state IN ('queued','exporting')"),
                                  ('clip_scans', "state='running'")):
            if store.db.execute(f'SELECT 1 FROM {table} WHERE broadcast_id IN ({marks}) AND {condition} LIMIT 1', targets).fetchone():
                raise ValueError('本场报告或切片任务还在运行，请完成或取消后再删除')

    def plan_for(sid):
        from archive_delete import record_ids
        records=record_ids(archive,sid)
        require_idle([r['id'] for r in records],sid)
        return DeletePlan(store,archive,sid)

    async def preview(request):
        return web.json_response(plan_for(request.match_info['sid']).public())

    async def remove(request):
        body=await request.json()
        if not isinstance(body,dict) or body.get('confirm') is not True or body.get('permanent') is not True:
            raise ValueError('请刷新页面，核对永久删除范围并确认；本场资料和本地文件将无法恢复')
        plan=plan_for(request.match_info['sid'])
        if body.get('token')!=plan.token:
            raise ValueError('本场资料已变化，请重新打开永久删除确认框')
        return web.json_response(plan.execute())

    app.router.add_get('/api/rooms/{rid}/text-panel', prepare_panel)
    app.router.add_post('/api/rooms/{rid}/clear-text-panel', clear_panel)
    app.router.add_get('/api/archives/{sid}/delete-preview', preview)
    app.router.add_delete('/api/archives/{sid}', remove)
