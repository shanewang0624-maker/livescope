"""数据层（Store）—— 从旧版 `app/server.py` 原样剥离。

剥离原则
────────────────────────────────────────────────────────────
- `Store` 与它依赖的四个纯函数（utcnow / monitoring_changes / normalize_url /
  scrub_snapshot）**逐字搬运**，不重写任何业务逻辑。
- 唯一改动：数据库文件名从写死的 `monitor.sqlite3` 变成构造参数 `db_name`，
  默认 `livescope.db`（R2 决策：新版起干净库，不迁旧 843MB）。

依赖模块都在 engines/ 内：archive.migrate 建观测/直播场次表，
danmaku.migrate 建 chat_messages / chat_connections 表。
"""

from __future__ import annotations

import json
import math
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from archive import migrate
from monitor_capacity import (DEFAULT_MAX_ROOMS, MAX_SAVED_ROOMS, asr_worker_count,
                              hardware_profile)

STATUSES = {"live", "offline", "unknown", "blocked", "error"}
RECORDING_DEFAULTS = {'segment_minutes': 0, 'record_limit_minutes': 0, 'record_quality': 'SD1',
                      'convert_mp4': True, 'record_mode': 'stream', 'page_recording_slots': 1}
QWEN_ASR_ENGINE = 'qwen3-asr-1.7b'
LEGACY_QWEN_ASR_ENGINES = {'qwen3-asr-0.6b'}


def normalize_asr_engine(engine):
    return QWEN_ASR_ENGINE if engine in LEGACY_QWEN_ASR_ENGINES else engine


def utcnow():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def monitoring_changes(changes):
    """A monitor action starts both text channels unless explicitly customized."""
    if not isinstance(changes, dict):
        return changes
    changes = dict(changes)
    if changes.get("enabled") is True:
        changes.setdefault("transcribe_enabled", True)
        changes.setdefault("chat_enabled", True)
    elif changes.get("enabled") is False:
        changes["transcribe_enabled"] = False
        changes["chat_enabled"] = False
    return changes


def normalize_url(value):
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError("请填写抖音直播间或主播主页链接")
    found = re.search(r"https?://[^\s<>\"'，。；！）)]+", value.strip())
    value = found.group(0) if found else value.strip()
    if value.startswith(("live.douyin.com/", "www.douyin.com/", "v.douyin.com/")):
        value = "https://" + value
    if re.fullmatch(r"\d{3,30}", value):
        value = "https://live.douyin.com/" + value
    p = urlsplit(value)
    if p.scheme not in {"http", "https"} or p.username or p.password or p.port not in (None, 80, 443):
        raise ValueError("请使用正常的抖音 HTTPS 链接")
    host = (p.hostname or "").lower()
    path = p.path.rstrip("/")
    if host in {"www.iesdouyin.com", "iesdouyin.com"} and path.startswith("/share/user/"):
        host, path = "www.douyin.com", path.replace("/share/user/", "/user/", 1)
    valid = (host == "live.douyin.com" and re.fullmatch(r"/\d{3,30}", path)) or (
        host in {"www.douyin.com", "douyin.com"} and re.fullmatch(r"/user/[A-Za-z0-9_-]{5,200}", path)
    ) or (host == "v.douyin.com" and re.fullmatch(r"/[A-Za-z0-9_-]{3,100}", path))
    if not valid:
        raise ValueError("支持 live.douyin.com 直播间、抖音主播主页和 v.douyin.com 分享链接")
    return urlunsplit(("https", "www.douyin.com" if host == "douyin.com" else host, path + ("/" if host == "v.douyin.com" else ""), "", ""))


def scrub_snapshot(snapshot):
    """Only persist the public normalized observation, never stream signing URLs."""
    keys = ("status", "nickname", "title", "room_id", "web_rid", "url", "online", "online_display", "likes", "total_viewers", "followers", "started_at", "avatar_url", "source", "error", "observed_at", "approx_fields", "broadcast_id")
    value = {k: snapshot.get(k) for k in keys}
    value["status"] = value["status"] if value["status"] in STATUSES else "unknown"
    value["observed_at"] = value["observed_at"] or utcnow()
    value["approx_fields"] = value["approx_fields"] or []
    value["stream_available"] = bool(snapshot.get("stream_url"))
    for key in ("online", "likes", "total_viewers", "followers"):
        n = value[key]
        if isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or n < 0:
            value[key] = None
    if value["source"] and str(value["source"]).startswith("http"):
        p = urlsplit(value["source"])
        value["source"] = urlunsplit((p.scheme, p.netloc, p.path, "", ""))
    return value


class Store:
    def __init__(self, data_dir, db_name="livescope.db"):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(self.data_dir / db_name)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS rooms (
          id TEXT PRIMARY KEY, url TEXT NOT NULL UNIQUE, name TEXT NOT NULL DEFAULT '',
          enabled INTEGER NOT NULL DEFAULT 0, interval_seconds INTEGER NOT NULL DEFAULT 30,
          alert_above INTEGER, alert_below INTEGER, record_enabled INTEGER NOT NULL DEFAULT 0,
          status TEXT NOT NULL DEFAULT 'unknown', last_attempt TEXT, last_success TEXT,
          error TEXT, latest TEXT, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS observations (
          id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
          observed_at TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS observations_room_time ON observations(room_id, observed_at);
        CREATE TABLE IF NOT EXISTS events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT, kind TEXT NOT NULL,
          message TEXT NOT NULL, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS speech_chunks (
          id INTEGER PRIMARY KEY AUTOINCREMENT, room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
          session_id TEXT NOT NULL, audio_path TEXT NOT NULL UNIQUE, start_seconds REAL NOT NULL,
          end_seconds REAL NOT NULL, captured_at TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
          text TEXT NOT NULL DEFAULT '', segments TEXT, model TEXT, elapsed_seconds REAL,
          completed_at TEXT, error TEXT
        );
        CREATE INDEX IF NOT EXISTS speech_room_time ON speech_chunks(room_id,captured_at);
        """)
        if 'transcribe_enabled' not in {r[1] for r in self.db.execute('PRAGMA table_info(rooms)')}:
            self.db.execute('ALTER TABLE rooms ADD COLUMN transcribe_enabled INTEGER NOT NULL DEFAULT 0')
        migrate(self.db)
        self.db.execute('CREATE INDEX IF NOT EXISTS speech_live_broadcast_status_time ON speech_chunks(room_id,broadcast_id,status,captured_at,id)')
        from danmaku import migrate as migrate_chat
        migrate_chat(self.db)
        if not self.setting('recording_preferences'):
            old=[dict(r) for r in self.db.execute('SELECT id,segment_minutes,record_limit_minutes,record_quality,convert_mp4 FROM rooms WHERE deleted=0 ORDER BY created_at,id')]
            variants=[{key:r[key] for key in RECORDING_DEFAULTS} for r in old]
            nondefault=[v for v in variants if v!=RECORDING_DEFAULTS]
            chosen=dict(nondefault[-1] if nondefault else variants[-1] if variants else RECORDING_DEFAULTS)
            chosen['convert_mp4']=bool(chosen['convert_mp4'])
            self.set_setting('recording_preferences_migration',json.dumps(old,ensure_ascii=False))
            self.set_setting('recording_preferences',json.dumps(chosen,ensure_ascii=False))
        self.db.execute("UPDATE speech_chunks SET status='pending' WHERE status='processing'")
        # Preserve a known account name when the platform's offline response omits it.
        for r in self.db.execute("SELECT id,latest FROM rooms WHERE name='' AND deleted=0").fetchall():
            latest=json.loads(r['latest'] or '{}')
            if not latest.get('nickname'):
                for old in self.db.execute("SELECT payload FROM observations WHERE room_id=? AND json_extract(payload,'$.nickname') IS NOT NULL ORDER BY id DESC LIMIT 1",(r['id'],)):
                    known=json.loads(old[0]).get('nickname')
                    if known:
                        latest['nickname']=known
                        self.db.execute('UPDATE rooms SET latest=? WHERE id=?',(json.dumps(latest,ensure_ascii=False),r['id']))
                        self.db.execute("UPDATE broadcasts SET name=? WHERE room_id=? AND name IN ('历史直播间','未命名直播间')",(known,r['id']))
                        break
        # Restore an avatar from the last successful observation if a later
        # status refresh left the current snapshot without one.
        for r in self.db.execute("SELECT id,latest FROM rooms WHERE deleted=0").fetchall():
            latest = json.loads(r['latest'] or '{}')
            if latest.get('avatar_url') or latest.get('avatar_revision'):
                continue
            old = self.db.execute(
                "SELECT payload FROM observations WHERE room_id=? AND json_extract(payload,'$.avatar_url') IS NOT NULL ORDER BY id DESC LIMIT 1",
                (r['id'],),
            ).fetchone()
            if not old:
                continue
            payload = json.loads(old[0] or '{}')
            if payload.get('avatar_url'):
                latest['avatar_url'] = payload['avatar_url']
                self.db.execute('UPDATE rooms SET latest=? WHERE id=?', (json.dumps(latest, ensure_ascii=False), r['id']))
        self.db.commit()

    def setting(self, key):
        row = self.db.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
        return row[0] if row else None

    def set_setting(self, key, value):
        self.db.execute("INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))
        self.db.commit()

    def monitoring_settings(self):
        try:
            value = json.loads(self.setting('monitoring_preferences') or '{}').get('max_rooms', DEFAULT_MAX_ROOMS)
        except (ValueError, TypeError, AttributeError):
            value = DEFAULT_MAX_ROOMS
        if type(value) is not int or not 1 <= value <= MAX_SAVED_ROOMS:
            value = DEFAULT_MAX_ROOMS
        return {'max_rooms': value}

    def room_order(self):
        try:
            value = json.loads(self.setting('room_order') or '[]')
        except (ValueError, TypeError):
            value = []
        return [str(item) for item in value if isinstance(item, (str, int))]

    def save_room_order(self, ids):
        if not isinstance(ids, list) or any(not isinstance(item, (str, int)) for item in ids):
            raise ValueError('直播间排序格式不正确')
        known = {str(row['id']) for row in self.db.execute('SELECT id FROM rooms WHERE deleted=0')}
        order = [str(item) for item in ids if str(item) in known]
        order += [rid for rid in sorted(known) if rid not in order]
        self.set_setting('room_order', json.dumps(order, ensure_ascii=False))
        return order

    def active_monitor_count(self):
        return self.db.execute('SELECT COUNT(*) FROM rooms WHERE deleted=0 AND (enabled=1 OR chat_enabled=1)').fetchone()[0]

    def capacity_status(self):
        hardware = hardware_profile()
        workers = asr_worker_count(hardware)
        maximum = self.monitoring_settings()['max_rooms']
        threads = self.setting('asr_cpu_threads')
        try: threads = int(threads)
        except (TypeError, ValueError): threads = 2
        threads = max(1, min(8, threads))
        asr_device = self.setting('asr_device')
        if asr_device not in ('cpu', 'cuda'): asr_device = 'cpu'
        saved_engine = self.setting('asr_engine')
        asr_engine = normalize_asr_engine(saved_engine) if saved_engine else QWEN_ASR_ENGINE
        if asr_engine not in ('whisper', QWEN_ASR_ENGINE): asr_engine = QWEN_ASR_ENGINE
        if saved_engine != asr_engine:
            self.set_setting('asr_engine', asr_engine)
        worker_mode = ('GPU + CPU' if asr_device == 'cuda' else '双 CPU') if workers > 1 else ('GPU' if asr_device == 'cuda' else 'CPU')
        return {'max_rooms': maximum, 'default_max_rooms': DEFAULT_MAX_ROOMS,
                'asr_cpu_threads': threads,
                'asr_workers': workers, 'asr_worker_mode': worker_mode,
                'asr_device': asr_device,
                'asr_engine': asr_engine,
                'max_saved_rooms': MAX_SAVED_ROOMS, 'enabled_rooms': self.active_monitor_count(),
                'collection_workers': min(maximum, hardware['poll_workers']),
                'hardware': {'logical_cpus': hardware['logical_cpus'], 'memory_gb': hardware['memory_gb']}}

    def save_monitoring_settings(self, changes):
        if not isinstance(changes, dict) or not set(changes).issubset({'max_rooms','asr_cpu_threads','asr_device','asr_engine'}) or not changes:
            raise ValueError('监控设置包含不支持的字段')
        maximum = changes.get('max_rooms')
        if 'max_rooms' in changes:
            if type(maximum) is not int or not 1 <= maximum <= MAX_SAVED_ROOMS:
                raise ValueError(f'监控账号上限需为 1—{MAX_SAVED_ROOMS} 的整数')
            active = self.active_monitor_count()
            if maximum < active:
                raise ValueError(f'当前已有 {active} 个账号开启监控，请先暂停部分账号，或将上限设为至少 {active}')
        threads = changes.get('asr_cpu_threads')
        if 'asr_cpu_threads' in changes and (type(threads) is not int or not 1 <= threads <= 8):
            raise ValueError('转写 CPU 线程数需为 1—8 的整数')
        device = changes.get('asr_device')
        if 'asr_device' in changes and device not in ('cpu', 'cuda'):
            raise ValueError('转写设备只能选择 CPU 或 NVIDIA GPU')
        engine = changes.get('asr_engine')
        if 'asr_engine' in changes and engine not in ('whisper', QWEN_ASR_ENGINE, *LEGACY_QWEN_ASR_ENGINES):
            raise ValueError('请选择有效的转写模型')
        engine = normalize_asr_engine(engine) if 'asr_engine' in changes else engine
        if 'asr_cpu_threads' in changes:
            self.set_setting('asr_cpu_threads', str(threads))
        if 'asr_device' in changes:
            self.set_setting('asr_device', device)
        if 'asr_engine' in changes:
            self.set_setting('asr_engine', engine)
        if 'max_rooms' not in changes:
            return self.capacity_status()
        self.set_setting('monitoring_preferences', json.dumps({'max_rooms': maximum}))
        return self.capacity_status()

    def recording_settings(self):
        return RECORDING_DEFAULTS | json.loads(self.setting('recording_preferences') or '{}')

    def save_recording_settings(self, changes):
        if not isinstance(changes,dict) or not changes or set(changes)-RECORDING_DEFAULTS.keys():
            raise ValueError('录像设置包含不支持的字段')
        for key,value in changes.items():
            if key in {'segment_minutes','record_limit_minutes'}:
                if type(value) is not int or not 0<=value<=720:raise ValueError('录像时长需为0—720分钟，0代表不限时。')
            elif key=='record_quality':
                if not isinstance(value,str) or value not in {'ORIGIN','FULL_HD1','HD1','SD1','SD2'}:raise ValueError('请选择有效画质')
            elif key=='record_mode':
                if value not in ('stream','page'):raise ValueError('请选择原视频或带弹幕录像')
            elif key=='page_recording_slots':
                if type(value) is not int or not 1<=value<=5: raise ValueError('带弹幕同时录制路数需为 1—5')
            elif type(value) is not bool:raise ValueError('MP4 选项必须为开启或关闭')
        result=self.recording_settings()|changes
        self.set_setting('recording_preferences',json.dumps(result,ensure_ascii=False))
        return result

    def close(self):
        self.db.close()

    def rooms(self):
        return [self.decode(row) for row in self.db.execute("SELECT * FROM rooms WHERE deleted=0 ORDER BY created_at,id")]

    def decode(self,row):
        if row is None:
            return None
        r = dict(row)
        r["enabled"] = bool(r["enabled"])
        r["record_enabled"] = bool(r["record_enabled"])
        r["transcribe_enabled"] = bool(r["transcribe_enabled"])
        r["chat_enabled"] = bool(r["chat_enabled"])
        r["convert_mp4"] = bool(r["convert_mp4"])
        r["latest"] = json.loads(r["latest"]) if r["latest"] else None
        r.update(self.recording_settings())
        return r

    def get(self, rid):
        return self.decode(self.db.execute("SELECT * FROM rooms WHERE id=? AND deleted=0", (rid,)).fetchone())

    def add(self, url, name=""):
        url = normalize_url(url)
        existing = self.db.execute("SELECT id,deleted FROM rooms WHERE url=?", (url,)).fetchone()
        if existing:
            if existing['deleted']:
                self.db.execute("UPDATE rooms SET deleted=0,enabled=0,record_enabled=0,transcribe_enabled=0 WHERE id=?",(existing['id'],));self.db.commit()
                return self.get(existing['id'])
            raise ValueError("这个直播间已在监控列表中")
        if len(self.rooms()) >= MAX_SAVED_ROOMS:
            raise ValueError(f"账号列表最多保存 {MAX_SAVED_ROOMS} 个直播间，请先移除不用的账号")
        rid = uuid.uuid4().hex[:12]
        self.db.execute("INSERT INTO rooms(id,url,name,created_at) VALUES(?,?,?,?)", (rid, url, str(name or "").strip()[:100], utcnow()))
        self.db.commit()
        self.event(rid, "added", "已添加直播间，等待首次检查")
        return self.get(rid)

    def update(self, rid, changes, validate_only=False, commit=True):
        room = self.get(rid)
        if not room:
            raise KeyError(rid)
        if isinstance(changes,dict) and set(changes)&RECORDING_DEFAULTS.keys():
            raise ValueError("录像参数已改为全局统一设置，请刷新页面后在全局录像设置修改。")
        allowed = {"name", "enabled", "interval_seconds", "alert_above", "alert_below", "record_enabled", "transcribe_enabled", "chat_enabled", "group_name"}
        if not isinstance(changes, dict) or not changes or set(changes) - allowed:
            raise ValueError("设置中包含不支持的字段")
        values = {}
        for key, val in changes.items():
            if key in {"enabled", "record_enabled", "transcribe_enabled", "chat_enabled", "convert_mp4"}:
                if type(val) is not bool:
                    raise ValueError("监控和录制开关必须为开启或关闭")
                values[key] = int(val)
            elif key in {"segment_minutes", "record_limit_minutes"}:
                minimum=1 if key=='segment_minutes' else 0
                if type(val) is not int or not minimum<=val<=720:raise ValueError('分段需为1—720分钟；总时长需为0—720分钟，0代表不限时。')
                values[key]=val
            elif key=='record_quality':
                if val not in {'ORIGIN','FULL_HD1','HD1','SD1','SD2'}:raise ValueError('请选择有效画质')
                values[key]=val
            elif key == "group_name":
                values[key]=str(val or '').strip()[:50]
            elif key == "name":
                values[key] = str(val or "").strip()[:100]
            elif key == "interval_seconds":
                if type(val) is not int or not 15 <= val <= 300:
                    raise ValueError("检查间隔需为 15 至 300 秒的整数")
                values[key] = val
            else:
                if val is not None and (type(val) is not int or not 0 <= val <= 10**10):
                    raise ValueError("人数阈值需为非负整数，留空表示关闭")
                values[key] = val
        if changes.get('enabled') is False:
            values['chat_enabled'] = 0
        combined = room | values
        if (combined['enabled'] or combined['chat_enabled']) and not (room['enabled'] or room['chat_enabled']):
            maximum = self.monitoring_settings()['max_rooms']
            if self.active_monitor_count() >= maximum:
                raise ValueError(f'已达到当前设置的 {maximum} 个监控账号上限，可在「设置 → 监控容量」调整，或先暂停一个账号')
        if combined["alert_above"] is not None and combined["alert_below"] is not None and combined["alert_below"] >= combined["alert_above"]:
            raise ValueError("低人数提醒阈值需要小于高人数提醒阈值")
        if validate_only:return combined
        sql = ",".join(f"{key}=?" for key in values)
        self.db.execute(f"UPDATE rooms SET {sql} WHERE id=?", (*values.values(), rid))
        if commit:self.db.commit()
        return self.get(rid)

    def add_monitored(self, url, name=""):
        room = self.add(url, name)
        maximum = self.monitoring_settings()['max_rooms']
        available = self.active_monitor_count() < maximum
        room = self.update(room["id"], monitoring_changes({"enabled": available}))
        note = "" if available else f"已添加为暂停状态：当前监控上限为 {maximum} 个，可在「设置 → 监控容量」调整后开启。"
        return room, note

    def update_monitors(self, ids, changes):
        changes = monitoring_changes(changes)
        for rid in ids:
            self.update(rid, changes, validate_only=True)
        try:
            rooms = [self.update(rid, changes, commit=False) for rid in ids]
            self.db.commit()
            return rooms
        except Exception:
            self.db.rollback()
            raise

    def delete(self, rid):
        self.db.execute("UPDATE rooms SET deleted=1,enabled=0,record_enabled=0,transcribe_enabled=0,chat_enabled=0 WHERE id=?", (rid,))
        self.db.commit()

    def event(self, rid, kind, message):
        self.db.execute("INSERT INTO events(room_id,kind,message,created_at) VALUES(?,?,?,?)", (rid, kind, message, utcnow()))
        self.db.commit()

    def events(self):
        return [dict(row) for row in self.db.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100")]

    def last_event(self, rid, kind):
        row = self.db.execute("SELECT created_at FROM events WHERE room_id=? AND kind=? ORDER BY id DESC LIMIT 1", (rid, kind)).fetchone()
        return row[0] if row else None

    def attempt(self, rid):
        self.db.execute("UPDATE rooms SET last_attempt=? WHERE id=?", (utcnow(), rid))
        self.db.commit()

    def observe(self, rid, snapshot, force_avatar=False):
        room = self.get(rid)
        if not room:
            return
        snap = scrub_snapshot(snapshot)
        previous_latest = room.get("latest") or {}
        for key in ("nickname", "title", "web_rid"):
            if not snap.get(key):
                snap[key] = previous_latest.get(key)
        # Keep the first trusted avatar captured for an account. Live-state
        # refreshes must not replace it with an empty or unrelated fallback.
        if (previous_latest.get("avatar_url") or previous_latest.get('avatar_revision') == 'rejected') and (not force_avatar or not snap.get("avatar_url")):
            snap["avatar_url"] = previous_latest.get("avatar_url")
        snap['avatar_revision'] = (uuid.uuid4().hex if force_avatar and snapshot.get('avatar_url')
                                   else previous_latest.get('avatar_revision', ''))
        payload = json.dumps(snap, ensure_ascii=False)
        self.db.execute("INSERT INTO observations(room_id,observed_at,status,payload,broadcast_id) VALUES(?,?,?,?,?)", (rid, snap["observed_at"], snap["status"], payload,snapshot.get("broadcast_id")))
        success = snap["status"] in {"live", "offline"}
        transient = (snap["status"] == "error" and previous_latest.get("status") in {"live", "offline"}
                     and (snapshot.get("error_code") == "collection_timeout"
                          or any(token in (snap.get("error") or "") for token in ("超时", "超过 32 秒", "暂时失败", "页面响应"))))
        display_status = previous_latest["status"] if transient else snap["status"]
        display_error = None if transient else snap["error"]
        self.db.execute("UPDATE rooms SET status=?,error=?,latest=?,last_success=? WHERE id=?", (
            display_status, display_error, payload if success else json.dumps(room["latest"], ensure_ascii=False) if room["latest"] else None,
            snap["observed_at"] if success else room["last_success"], rid))
        self.db.commit()
        label = room["name"] or snap.get("nickname") or "直播间"
        previous = (room["latest"] or {}).get("status")
        if success and previous != snap["status"]:
            kind = "live" if snap["status"] == "live" else "offline"
            self.event(rid, kind, f"{label}：{'检测到直播中' if kind == 'live' else '确认当前未开播'}")
        elif not success and not transient and (room["status"] != snap["status"] or room["error"] != snap["error"]):
            self.event(rid, "collection_error", f"{label}：{snap['error'] or '暂未取得可确认的直播状态'}")
        if snap["status"] == "live" and snap["online"] is not None:
            approx = "约 " if "online" in snap["approx_fields"] else ""
            for kind, threshold, triggered in (
                ("above", room["alert_above"], room["alert_above"] is not None and snap["online"] > room["alert_above"]),
                ("below", room["alert_below"], room["alert_below"] is not None and snap["online"] < room["alert_below"]),
            ):
                last = self.last_event(rid, kind)
                cooled = not last or (datetime.now(timezone.utc) - datetime.fromisoformat(last)).total_seconds() >= 300
                if triggered and cooled:
                    self.event(rid, kind, f"{label}：在线 {approx}{snap['online']:,} 人，{'高于' if kind == 'above' else '低于'} {threshold:,} 人")

    def history(self, rid, hours=24):
        since = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")
        return [json.loads(row[0]) for row in self.db.execute("SELECT payload FROM observations WHERE room_id=? AND observed_at>=? ORDER BY observed_at,id", (rid, since))]

