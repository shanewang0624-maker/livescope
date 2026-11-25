"""Opt-in live audio segmentation and local, persistent speech transcripts."""
from __future__ import annotations
import asyncio
import contextlib
import contextvars
import csv
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from recorder import Recorder
from asr_config import compute_type_for_device
from monitor_capacity import asr_worker_count
import hub  # LiveScope：事件总线

CHUNK_SECONDS = 30
ASR_TIMEOUT_SECONDS = 180
MAX_ASR_ATTEMPTS = 3
ASR_WORKER_COUNT = asr_worker_count()
LOG = logging.getLogger("live-monitor.speech")


def configured_asr_engine():
    engine = os.environ.get("LIVE_TRANSCRIBE_ENGINE", "whisper").strip().lower()
    device = os.environ.get("LIVE_TRANSCRIBE_DEVICE", "cpu").strip().upper() or "CPU"
    if engine in {"qwen3-asr-0.6b", "qwen3-asr-1.7b"}:
        precision = "FP16" if device == "CUDA" else "FP32"
        try:
            resolved = str(Path(os.environ.get("LIVE_QWEN_ASR_MODEL_DIR", "")).resolve()).lower()
        except Exception:
            resolved = os.environ.get("LIVE_QWEN_ASR_MODEL_DIR", "").lower()
        return f"Qwen3-ASR-1.7B · 本地 {'NVIDIA GPU' if device == 'CUDA' else device} {precision}"
    model_dir = Path(os.environ.get("LIVE_TRANSCRIBE_MODEL_DIR", "")).name.lower()
    model_label = model_dir.replace("faster-whisper-", "").replace("whisper-", "") or "large-v3-turbo"
    compute_type = compute_type_for_device(device.lower()).upper()
    return f"Whisper {model_label} · 本地 {'NVIDIA GPU' if device == 'CUDA' else device} {compute_type}"

DEFAULT_TRANSCRIPT_REPLACEMENTS = {
    # Corrections confirmed from the user's live-selling vocabulary. Keep this
    # list phrase-based and conservative; raw ASR segments remain available.
    "一瞎眼内": "172以内",
    "当群似穿": "当裙子穿",
    "当群子穿": "当裙子穿",
    "群似穿": "裙子穿",
    "二毛的纱线": "澳毛的纱线",
    "二毛纱线": "澳毛纱线",
    "奥毛的纱线": "澳毛的纱线",
    "轻国领形": "青果领型",
    "腰风": "腰封",
    "风腰": "腰封",
    "脱尾裙摆": "拖尾裙摆",
    "鱼尾脱尾": "鱼尾拖尾",
    "脱尾": "拖尾",
    "下板": "下摆",
    "裙脉": "裙摆",
    "钓盘": "裙摆",
    "麻干": "麻杆",
    "脸裤": "连裤袜",
    "连裤二": "连裤袜",
    "棉杀": "棉纱",
    "有机面纱": "有机棉纱",
    "超细有机面纱": "超细有机棉纱",
    "脚花": "绞花",
    "小脚花": "小绞花",
    "卡奇色": "卡其色",
    "蜂蜜卡奇色": "蜂蜜卡其色",
    "异天": "逆天",
    "实毛": "时髦",
    "模灯": "摩登",
    "支发": "织法",
    "险胖": "显胖",
    "折肉": "遮肉",
    "可拆卸的蝴蝶节": "可拆卸的蝴蝶结",
    "完全不起求": "完全不起球",
    "洋毛": "羊毛",
    "群衣穿": "裙子穿",
    "腰伸": "腰身",
    "黑鸡山羊反容皮": "黑金山羊反绒皮",
    "这个额色就是虚异槽子": "这个颜色是薰衣草紫",
    "山本药丝": "山本耀司",
    "山本腰丝": "山本耀司",
    "山本耀寺": "山本耀司",
    "门巾": "门襟",
    "门金": "门襟",
    "大翻里": "大翻领",
    "裸服穿": "裸穿",
    "裸服": "裸穿",
    "贼氧气": "贼洋气",
    "非常氧气": "非常洋气",
    "巨阳线": "巨洋气",
    "小乐器": "小个子",
    "小围箱": "小围巾",
    "中马穷到115": "中码穿到115",
    "小马穷到105": "小码穿到105",
    "卡砂拍小": "卡码拍小",
    "卡马往大拍": "卡码往大拍",
    "暗黑一感": "暗黑感",
    "磨灯感": "摩登感",
    "一奏小马": "一套小码",
    "柯立容": "颗粒绒",
    "姚立容": "摇粒绒",
    "裤色搜紧腰": "裤子松紧腰",
    "商议一样": "上衣一样",
    "仮格": "价格",
    "瘦瘸": "瘦瘦",
    "宁常不要短": "宁长不要短",
    "绅士品": "奢侈品",
    "兜兜帽": "兜帽",
    "暖黑挂": "暗黑挂",
    "很潺": "很潮",
    "老前色": "老钱色",
    "高尼夫球场": "高尔夫球场",
    "鱼量": "余量",
    "有腱线": "有肩线",
    "裤衫": "裤子",
    "一奥巨出": "一套巨舒服",
    "这巨出": "这巨舒服",
    "一奏必入": "一套必入",
    "巨石毛": "巨时髦",
    "特石毛": "特时髦",
    "石毛贵气": "时髦贵气",
    "单穷": "单穿",
    "裤字": "裤子",
    "小唇穿": "小纯穿",
    "一奏S": "一套S",
    "米灰米灵": "米灰色",
    "米灵色": "米灰色",
    "米灵": "米灰",
    "米灴": "米灰",
    "小船是": "小纯是",
    "全面料弹力": "全身面料弹力",
}

PROMPT_ECHOES = {
    "价格和尺码请按主播原话识别",
    "数字、价格和尺码请按主播原话识别",
    "尺码和尺码请按主播原话识别",
    "请按主播原话识别",
    "这种简体中文是普通话直播的原话",
}

CTA_REPETITION = re.compile(r"请?点赞[、,，\s]*订阅[、,，\s]*转发(?:[、,，\s]*打赏){2,}")
CTA_ONLY_CHARS = set("请点赞订阅转发打赏、,，。.!！？? ")
REPEATED_HALLUCINATION_PHRASES = (
    "这些简体中文是一个很大的计划",
    "这种简体中文是普通话直播的原话",
    "这种简体中文的",
    "这种简体中文",
    "这次的简体中文是《可拆卸的蝴蝶节》",
    "这件衣服是非常受调的",
    "这种东西是非常好看的",
    "这款是最后一款的",
    "一周能放的",
    "鱼尾的",
)


def load_transcript_replacements(data_dir):
    """Load user-editable phrase corrections without making the DB mandatory."""
    replacements = dict(DEFAULT_TRANSCRIPT_REPLACEMENTS)
    path = Path(data_dir) / "transcript-lexicon.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        custom = payload.get("replacements", {}) if isinstance(payload, dict) else {}
        if isinstance(custom, dict):
            for source, target in custom.items():
                if isinstance(source, str) and source.strip() and isinstance(target, str) and target.strip():
                    replacements[source] = target
    except (OSError, ValueError, TypeError):
        pass
    return sorted(replacements.items(), key=lambda item: len(item[0]), reverse=True)


def clean_transcript(text, replacements):
    """Apply exact phrase corrections while preserving the raw ASR segments."""
    cleaned = " ".join(str(text or "").split())
    if cleaned.rstrip("。！？!? ") in PROMPT_ECHOES:
        return "", [{"from": cleaned, "to": ""}]
    compact = cleaned.replace(" ", "")
    if compact.count("打赏") >= 3 and compact and set(compact) <= CTA_ONLY_CHARS:
        return "", [{"from": cleaned, "to": ""}]
    repeated_cta = CTA_REPETITION.search(cleaned)
    if repeated_cta:
        replacement = "请点赞、订阅、转发、打赏"
        cleaned = CTA_REPETITION.sub(replacement, cleaned)
    changes = []
    if repeated_cta:
        changes.append({"from": repeated_cta.group(0), "to": replacement})
    for phrase in REPEATED_HALLUCINATION_PHRASES:
        separator = r"[、,，。.!！？?：:\s]*"
        pattern = re.compile(r"(?:" + re.escape(phrase) + separator + r"){3,}")
        match = pattern.search(cleaned)
        if not match:
            continue
        remainder = pattern.sub("", cleaned).strip(" 、,，。.!！？?：:")
        if not remainder or remainder in {"这些", "这种", "这款", "这件"} or re.fullmatch(r"(?:这些|这种|这款|这件)?鱼尾的?", remainder):
            return "", [{"from": match.group(0), "to": ""}]
        cleaned = pattern.sub("", cleaned)
        changes.append({"from": match.group(0), "to": ""})
    for source, target in replacements:
        if source in cleaned:
            cleaned = cleaned.replace(source, target)
            changes.append({"from": source, "to": target})
    return cleaned, changes


def clean_transcript_segments(segments, replacements):
    """Store only cleaned segment text; timing metadata remains unchanged."""
    cleaned_segments = []
    for segment in segments or []:
        if not isinstance(segment, dict):
            continue
        item = dict(segment)
        item["text"], _ = clean_transcript(item.get("text", ""), replacements)
        if item["text"]:
            cleaned_segments.append(item)
    return cleaned_segments


class AudioRecorder(Recorder):
    def __init__(self, data_dir):
        super().__init__(data_dir)
        self.recordings_dir = self.data_dir / "transcription-audio"

    def _prepare_output(self, room_id):
        anchor = datetime.now(timezone.utc)
        folder = (self.recordings_dir / room_id / anchor.strftime("%Y%m%d-%H%M%S-%f")).resolve()
        if not folder.is_relative_to(self.recordings_dir.resolve()):
            raise ValueError("音频保存目录无效")
        folder.mkdir(parents=True, exist_ok=False)
        (folder / "session.json").write_text(json.dumps({"room_id":room_id,"session_id":folder.name,"capture_started_at":anchor.isoformat(),"broadcast_id":self.contexts.get(room_id,{}).get("broadcast_id")},ensure_ascii=False),encoding="utf-8")
        return folder / "chunk-%06d.wav"

    def _ffmpeg_args(self, ffmpeg, stream_url, output):
        return (ffmpeg, "-hide_banner", "-nostats", "-loglevel", "error",
                "-protocol_whitelist", "http,https,tcp,tls,crypto",
                "-rw_timeout", "15000000", "-i", stream_url,
                "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                "-f", "segment", "-segment_time", str(CHUNK_SECONDS), "-reset_timestamps", "1",
                "-segment_list", str(output.parent / "segments.csv"), "-segment_list_type", "csv", "-n", str(output))

    @staticmethod
    def _has_output(filename):
        return any(p.stat().st_size > 44 for p in Path(filename).parent.glob("chunk-*.wav"))


class SpeechService:
    def __init__(self, data_dir, store, worker_count=None):
        self.store = store
        self.audio = AudioRecorder(Path(data_dir))
        self.worker_count = max(1, int(worker_count or ASR_WORKER_COUNT))
        self.workers = [None] * self.worker_count
        self.worker_configs = [None] * self.worker_count
        self.stderr_tasks = [None] * self.worker_count
        self.worker_tasks = []
        self.worker_context = contextvars.ContextVar(f"speech_worker_{id(self)}", default=0)
        self.task = None
        self.closed = False
        self.active = None
        self.active_jobs = {}
        self.worker_locks = [asyncio.Lock() for _ in range(self.worker_count)]
        self.background_active = False
        self.last_errors = {}
        self.scan_marks = {}
        self.last_scan = 0
        self.last_queue_maintenance = 0
        self.heartbeat = time.monotonic()
        self.active_since = None
        self.scan_error = None
        self.scan_started = None
        self.transcript_replacements = load_transcript_replacements(data_dir)
        columns={row[1] for row in store.db.execute('PRAGMA table_info(speech_chunks)')}
        for name, declaration in [('attempts','INTEGER NOT NULL DEFAULT 0'),('retry_after','REAL NOT NULL DEFAULT 0')]:
            if name not in columns:store.db.execute(f'ALTER TABLE speech_chunks ADD COLUMN {name} {declaration}')
        store.db.execute('CREATE INDEX IF NOT EXISTS speech_pending_queue ON speech_chunks(status,retry_after,id)')
        store.db.commit()

    def _managed_audio_path(self, audio_path):
        root = self.audio.recordings_dir.resolve()
        try:
            path = Path(str(audio_path)).resolve()
            if path.suffix.lower() != '.wav' or not path.is_relative_to(root):
                return None
            return path
        except OSError:
            return None

    def _remove_audio_file(self, audio_path):
        path = self._managed_audio_path(audio_path)
        if path is None:
            LOG.warning('Skipped audio cleanup outside managed WAV directory')
            return False
        try:
            if path.is_file():
                path.unlink()
                return True
        except OSError as exc:
            LOG.warning('Could not remove recognized audio file: %s', type(exc).__name__)
        return False

    def defer_cancelled_audio(self):
        rows = self.store.db.execute(
            "SELECT id,audio_path FROM speech_chunks WHERE status='cancelled'"
        ).fetchall()
        ids = [row['id'] for row in rows
               if (path := self._managed_audio_path(row['audio_path'])) is not None and path.is_file()]
        if ids:
            placeholders = ','.join('?' for _ in ids)
            self.store.db.execute(
                f"UPDATE speech_chunks SET status='deferred',error='已移出实时队列，音频保留',attempts=0,retry_after=0 "
                f"WHERE status='cancelled' AND id IN ({placeholders})", ids)
            self.store.db.commit()
            LOG.info('Deferred %s cancelled audio files without deleting them', len(ids))
        return len(ids)

    def maintain_realtime_queue(self):
        """Keep only fresh audio from actively monitored live rooms in the queue."""
        live = self.store.db.execute("""
            SELECT b.id FROM broadcasts b JOIN rooms r ON r.id=b.room_id
            WHERE b.state='live' AND b.ended_at IS NULL AND b.deleted_at IS NULL
              AND r.enabled=1 AND r.transcribe_enabled=1
              AND julianday(b.last_seen)>=julianday('now','-5 minutes')
            LIMIT 1
        """).fetchone()
        if live:
            changed = self.store.db.execute("""
                UPDATE speech_chunks SET status='deferred',error='已移出实时队列，音频保留'
                WHERE status='pending' AND NOT EXISTS (
                    SELECT 1 FROM broadcasts b JOIN rooms r ON r.id=b.room_id
                    WHERE b.id=speech_chunks.broadcast_id AND b.room_id=speech_chunks.room_id
                      AND b.state='live' AND b.ended_at IS NULL AND b.deleted_at IS NULL
                      AND r.enabled=1 AND r.transcribe_enabled=1
                      AND julianday(b.last_seen)>=julianday('now','-5 minutes')
                      AND julianday(speech_chunks.captured_at)>=julianday('now','-10 minutes')
                )
            """).rowcount
            if changed:
                LOG.info('Deferred %s non-realtime audio chunks while live capture is active', changed)
            # Long streaming days keep at least one room live for hours, so the
            # "only drain when everything is offline" rule never fired and the
            # archive grew without bound. Drip one backlog chunk at a time while
            # the realtime queue is short, so it keeps draining during the day.
            active = self.store.db.execute(
                "SELECT COUNT(*) FROM speech_chunks WHERE status IN ('pending','processing')"
            ).fetchone()[0]
            now = time.monotonic()
            if (active < 5 and now - getattr(self, '_last_backlog_drip', 0.0) >= 30
                    and self.store.db.execute(
                        "SELECT 1 FROM speech_chunks WHERE status='deferred' LIMIT 1").fetchone()):
                self.store.db.execute("""
                    UPDATE speech_chunks SET status='pending',error=NULL,retry_after=0
                    WHERE id=(SELECT id FROM speech_chunks WHERE status='deferred'
                              ORDER BY julianday(captured_at),id LIMIT 1)
                """)
                self._last_backlog_drip = now
        else:
            # Drain just one deferred item at a time while the live queue is idle.
            self.store.db.execute("""
                UPDATE speech_chunks SET status='pending',error=NULL,retry_after=0
                WHERE id=(SELECT id FROM speech_chunks WHERE status='deferred'
                          ORDER BY julianday(captured_at),id LIMIT 1)
                  AND NOT EXISTS (SELECT 1 FROM speech_chunks WHERE status IN ('pending','processing'))
            """)
        self.store.db.commit()

    def purge_transcribed_audio(self):
        rows = self.store.db.execute(
            "SELECT audio_path FROM speech_chunks WHERE status IN ('done','silent')"
        ).fetchall()
        removed = sum(self._remove_audio_file(row['audio_path']) for row in rows)
        if removed:
            LOG.info('Removed %s audio files whose transcription had completed', removed)
        return removed

    def status(self, rid, panel=None):
        audio = self.audio.status(rid)
        capture_error = audio.get("error")
        if capture_error == "直播流地址为空或格式无效。":
            capture_error = "已检测到开播，但暂未取得音频地址，程序会继续尝试解析。"
        row = self.store.db.execute("SELECT COUNT(*) AS chunks, SUM(status='done') AS done, SUM(status='silent') AS silent, SUM(status IN ('pending','processing')) AS pending, SUM(status='deferred') AS deferred, SUM(status='error') AS failed, MAX(completed_at) AS last_completed, MAX(CASE WHEN status IN ('done','silent') THEN completed_at END) AS last_successful_completed, MIN(CASE WHEN status IN ('pending','processing') THEN captured_at END) AS oldest_pending FROM speech_chunks WHERE room_id=?", (rid,)).fetchone()
        counts = dict(row)
        from history_controls import panel_counts
        counts['panel_done'] = panel_counts(self.store, rid, panel=panel)['done']
        for field in ("chunks","done","silent","pending","deferred","failed"):
            counts[field] = counts[field] or 0
        engine = configured_asr_engine()
        if self.worker_count > 1:
            device = os.environ.get('LIVE_TRANSCRIBE_DEVICE', 'cpu').strip().lower()
            engine += ' · GPU+CPU双路' if device == 'cuda' else ' · CPU双路'
        return {"audio_state":audio["state"],"audio_retry_in_seconds":audio.get("retry_in_seconds",0),"audio_network_mode":audio.get("network_mode","system"),"audio_write_age_seconds":audio.get("write_age_seconds"),"audio_bytes":audio.get("bytes",0),"processing":rid in {item[0] for item in self.active_jobs.values()},"error":self.last_errors.get(rid) or capture_error or self.scan_error,"chunk_seconds":CHUNK_SECONDS,"engine":engine,"worker_count":self.worker_count,"active_workers":len(self.active_jobs),"counts":counts,"backlog_warning":"正在优先识别直播内容，积压音频会在实时片段空档继续处理。" if counts["pending"]>=4 else None}

    async def sync(self, room, snapshot):
        previous=self.audio.contexts.get(room['id'],{}).get('broadcast_id')
        if previous and previous!=room.get('broadcast_id'):
            await self.stop(room['id'])
        return await self.audio.sync(room | {"record_enabled":bool(room.get("transcribe_enabled"))}, snapshot)

    async def stop(self, rid):
        await self.audio.stop(rid)
        self.scan_marks.clear()  # FFmpeg writes the final closed segment on stop.

    def _read_segments(self):
        """Filesystem work runs outside the event loop; SQLite stays on its owner thread."""
        records=[];marks={}
        for manifest in self.audio.recordings_dir.glob("*/*/session.json"):
            index=manifest.with_name('segments.csv')
            try:
                stamp=index.stat().st_mtime_ns
                if self.scan_marks.get(str(index))==stamp:continue
                meta=json.loads(manifest.read_text(encoding='utf-8'))
                anchor=datetime.fromisoformat(meta['capture_started_at'])
                parent=index.parent.resolve()
                with index.open(newline='',encoding='utf-8-sig') as handle:
                    for row in csv.reader(handle):
                        if len(row)!=3:continue
                        wav=(parent/row[0]).resolve()
                        if wav.parent!=parent or wav.suffix!='.wav' or not wav.is_file():continue
                        start,end=float(row[1]),float(row[2])
                        if not (0<=start<end) or end-start>CHUNK_SECONDS+2 or wav.stat().st_size<=44:continue
                        records.append((meta['room_id'],meta['session_id'],str(wav),start,end,
                            (anchor+timedelta(seconds=start)).isoformat(timespec='milliseconds'),meta.get('broadcast_id')))
                marks[str(index)]=stamp
            except (OSError,ValueError,KeyError,csv.Error):continue
        return records,marks

    def _queue_records(self,records):
        allowed={row[0] for row in self.store.db.execute('SELECT id FROM rooms WHERE deleted=0')}
        broadcasts={row[0] for row in self.store.db.execute('SELECT id FROM broadcasts WHERE deleted_at IS NULL')}
        self.store.db.executemany("INSERT OR IGNORE INTO speech_chunks(room_id,session_id,audio_path,start_seconds,end_seconds,captured_at,broadcast_id,status) VALUES(?,?,?,?,?,?,?,'pending')",
            [r for r in records if r[0] in allowed and (not r[6] or r[6] in broadcasts)])
        self.store.db.commit()

    def scan(self):
        records,marks=self._read_segments()
        self._queue_records(records)
        self.scan_marks.update(marks)

    async def scan_async(self):
        # Do not let cancellation overlap another scan or closing the database.
        work=asyncio.create_task(asyncio.to_thread(self._read_segments))
        try:records,marks=await asyncio.shield(work)
        except asyncio.CancelledError:
            await work
            raise
        for offset in range(0,len(records),200):
            self._queue_records(records[offset:offset+200])
            await asyncio.sleep(0)
        self.scan_marks.update(marks)

    def _worker_config(self, index):
        engine = os.environ.get('LIVE_TRANSCRIBE_ENGINE', 'whisper').strip().lower() or 'whisper'
        device = os.environ.get('LIVE_TRANSCRIBE_DEVICE', 'cpu').strip().lower() or 'cpu'
        try:
            cpu_threads = max(1, int(os.environ.get('LIVE_ASR_CPU_THREADS', '2')))
        except ValueError:
            cpu_threads = 2
        worker_device = 'cpu' if self.worker_count > 1 and index == 1 and device == 'cuda' else device
        if worker_device == 'cpu' and self.worker_count > 1:
            cpu_threads = max(1, cpu_threads // self.worker_count)
        model_dir = os.environ.get('LIVE_QWEN_ASR_MODEL_DIR', '') if engine.startswith('qwen3-asr-') else ''
        return engine, worker_device, str(cpu_threads), model_dir

    async def _ensure_worker(self, index):
        worker = self.workers[index]
        config = self._worker_config(index)
        if worker and worker.returncode is None and self.worker_configs[index] != config:
            await self._kill_worker(index)
            worker = None
        if worker and worker.returncode is None:
            return worker
        python = sys.executable
        if config[0] in {'qwen3-asr-0.6b', 'qwen3-asr-1.7b'}:
            python = os.environ.get('LIVE_QWEN_ASR_PYTHON', python)
        args = [python,"-B","-u",str(Path(__file__).with_name("asr_worker.py"))]
        options = {"stdin":asyncio.subprocess.PIPE,"stdout":asyncio.subprocess.PIPE,"stderr":asyncio.subprocess.PIPE}
        worker_env = os.environ.copy()
        worker_env['LIVE_TRANSCRIBE_DEVICE'] = config[1]
        worker_env['LIVE_ASR_CPU_THREADS'] = config[2]
        if hasattr(subprocess,"CREATE_NO_WINDOW"):
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        spawning = asyncio.create_task(asyncio.create_subprocess_exec(*args,env=worker_env,**options))
        try:
            worker = await asyncio.shield(spawning)
            self.workers[index] = worker
            self.worker_configs[index] = config
        except asyncio.CancelledError:
            process = await spawning
            if process.returncode is None:
                process.kill()
                await process.wait()
            raise
        async def drain(process):
            while await process.stderr.read(4096):
                pass
        self.stderr_tasks[index] = asyncio.create_task(drain(worker))
        return worker

    async def _kill_worker(self, index=None):
        if index is None:
            indices = range(len(self.workers)) if self.closed else (self.worker_context.get(),)
        else:
            indices = (index,)
        for worker_index in indices:
            worker = self.workers[worker_index]
            if worker and worker.returncode is None:
                worker.kill()
                await worker.wait()
            self.workers[worker_index] = None
            self.worker_configs[worker_index] = None
            task = self.stderr_tasks[worker_index]
            if task:
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
                self.stderr_tasks[worker_index] = None

    def responsive(self):
        now = time.monotonic()
        if self.active_jobs:
            return all(now - started < ASR_TIMEOUT_SECONDS + 30 for _, started in self.active_jobs.values())
        if self.scan_started is not None:
            return now - self.scan_started < 120
        return now - self.heartbeat < 20

    async def _transcribe(self, job):
        index = self.worker_context.get()
        async with self.worker_locks[index]:
            try:
                return await asyncio.wait_for(self._exchange(job), ASR_TIMEOUT_SECONDS)
            except BaseException:
                await self._kill_worker(self.worker_context.get())
                raise

    async def transcribe_background(self, path):
        """Yield between short file segments; never interleave worker JSON replies."""
        def live_busy():
            return bool(self.active_jobs) or bool(self.store.db.execute(
                "SELECT 1 FROM speech_chunks WHERE status='pending' AND retry_after<=? LIMIT 1",
                (time.time(),)).fetchone())
        if self.closed or live_busy():
            return None
        async with self.worker_locks[0]:
            if self.closed or live_busy():
                return None
            self.background_active = True
            try:
                return await asyncio.wait_for(self._exchange({'audio_path': str(path)}), ASR_TIMEOUT_SECONDS)
            except BaseException:
                await self._kill_worker(self.worker_context.get())
                raise
            finally:
                self.background_active = False

    async def _exchange(self, job):
        index = self.worker_context.get()
        worker = await self._ensure_worker(index)
        worker.stdin.write((json.dumps({'path': job['audio_path']}) + '\n').encode('utf-8'))
        await worker.stdin.drain()
        line = await worker.stdout.readline()
        if not line:
            raise RuntimeError('本地转写进程退出，程序将自动重建并有限重试')
        return json.loads(line)

    def recover_orphaned_processing(self):
        """Requeue chunks a previous run left mid-transcription.

        A hard stop (power loss, killed process) leaves rows stuck in
        'processing'. They are never retried, and because the offline drain
        requires an idle queue they also block every later backlog pass, so
        the audio would sit there forever. The audio file is still on disk, so
        putting the row back in the queue simply transcribes it again.
        """
        try:
            cursor = self.store.db.execute(
                "UPDATE speech_chunks SET status='pending',retry_after=0 WHERE status='processing'")
            self.store.db.commit()
        except Exception:
            LOG.exception('Could not requeue orphaned transcription chunks')
            return 0
        if cursor.rowcount:
            LOG.info('Requeued %s transcription chunk(s) left processing by a previous run', cursor.rowcount)
        return cursor.rowcount

    async def run(self):
        self.recover_orphaned_processing()
        self.defer_cancelled_audio()
        self.purge_transcribed_audio()
        self.maintain_realtime_queue()
        self.worker_tasks = [asyncio.create_task(self._run_worker(index)) for index in range(self.worker_count)]
        while not self.closed:
            self.heartbeat = time.monotonic()
            if time.monotonic()-self.last_scan>=5:
                self.scan_started = time.monotonic()
                try:
                    await self.scan_async()
                    self.scan_error = None
                except (OSError, ValueError) as exc:
                    self.scan_error = '读取已保存音频暂时失败，稍后自动重试；原音频保留。请检查磁盘是否可用。'
                    LOG.warning('Audio scan failed: %s', type(exc).__name__)
                finally:
                    self.scan_started = None
                    self.last_scan=time.monotonic()
            if time.monotonic()-self.last_queue_maintenance>=2:
                self.maintain_realtime_queue()
                self.last_queue_maintenance=time.monotonic()
            await asyncio.sleep(.5)
        for task in self.worker_tasks:
            task.cancel()
        await asyncio.gather(*self.worker_tasks,return_exceptions=True)
        self.worker_tasks.clear()

    async def _run_worker(self, index):
        realtime_streak = 0
        served = {}
        turn = 0
        while not self.closed:
            self.heartbeat = time.monotonic()
            row = self.store.db.execute("""
                SELECT s.*, CASE WHEN EXISTS (
                    SELECT 1 FROM speech_chunks previous
                    WHERE previous.room_id=s.room_id
                      AND previous.broadcast_id IS s.broadcast_id
                      AND (s.broadcast_id IS NOT NULL OR previous.session_id=s.session_id)
                      AND previous.status IN ('done','silent','processing')
                ) THEN 0 ELSE 1 END AS needs_first_result,
                CASE WHEN EXISTS (
                    SELECT 1 FROM broadcasts b WHERE b.id=s.broadcast_id
                      AND b.state='live' AND b.ended_at IS NULL AND b.deleted_at IS NULL
                      AND julianday(b.last_seen)>=julianday('now','-5 minutes')
                ) THEN 0 ELSE 1 END AS live_priority
                FROM speech_chunks AS s
                WHERE s.status='pending' AND s.retry_after<=?
                ORDER BY CASE WHEN EXISTS (
                    SELECT 1 FROM broadcasts AS b
                    WHERE b.id=s.broadcast_id AND b.state='live' AND b.ended_at IS NULL AND b.deleted_at IS NULL
                      AND julianday(b.last_seen)>=julianday('now','-5 minutes')
                ) AND julianday(s.captured_at)>=julianday('now','-10 minutes') THEN 0
                WHEN EXISTS (
                    SELECT 1 FROM broadcasts AS b
                    WHERE b.id=s.broadcast_id AND b.state='live' AND b.ended_at IS NULL AND b.deleted_at IS NULL
                      AND julianday(b.last_seen)>=julianday('now','-5 minutes')
                ) THEN 1 ELSE 2 END,
                julianday(s.captured_at), s.id
            """,(time.time(),)).fetchall()
            # Keep the oldest eligible chunk in each room; rotate rooms rather
            # than allowing one room's backlog to occupy every worker turn.
            candidates = {}
            for candidate in row:
                candidates.setdefault(candidate['room_id'], candidate)
            def priority(candidate):
                key = (candidate['room_id'], candidate['broadcast_id'] or candidate['session_id'])
                first = candidate['needs_first_result'] and candidate['attempts'] == 0 and key not in served
                return (candidate['live_priority'], not first, served.get(key, -1), candidate['id'])
            row = min(candidates.values(), key=priority) if candidates else None
            first_result = row is not None and priority(row)[1] is False
            realtime_row = row
            if not row or (realtime_streak >= 6 and not first_result):
                # Use spare capacity even while a live room is recording. Keeping
                # deferred audio gated on the end of all broadcasts starves it.
                row = self.store.db.execute("""
                    SELECT s.* FROM speech_chunks s
                    JOIN rooms r ON r.id=s.room_id AND r.deleted=0
                    LEFT JOIN broadcasts b ON b.id=s.broadcast_id
                    WHERE s.status='deferred' AND s.retry_after<=?
                      AND (s.broadcast_id IS NULL OR (b.id IS NOT NULL AND b.deleted_at IS NULL))
                    ORDER BY julianday(s.captured_at),s.id LIMIT 1
                """, (time.time(),)).fetchone()
                if row is None:
                    row = realtime_row
            if not row:
                await asyncio.sleep(1)
                continue
            job = dict(row)
            realtime_streak = 0 if job['status'] == 'deferred' else realtime_streak + 1
            started = time.monotonic()
            self.active_jobs[index] = (job["room_id"], started)
            self.active = job["room_id"]
            self.active_since = min(item[1] for item in self.active_jobs.values())
            claimed = self.store.db.execute("UPDATE speech_chunks SET status='processing',attempts=attempts+1 WHERE id=? AND status IN ('pending','deferred')",(job["id"],))
            if not claimed.rowcount:
                self.active_jobs.pop(index,None)
                self.active = next((item[0] for item in self.active_jobs.values()),None)
                self.active_since = min((item[1] for item in self.active_jobs.values()),default=None)
                await asyncio.sleep(0)
                continue
            self.store.db.commit()
            turn += 1
            served[(job['room_id'], job['broadcast_id'] or job['session_id'])] = turn
            token = self.worker_context.set(index)
            try:
                result = await self._transcribe(job)
                if not result.get("ok"):
                    raise RuntimeError(result.get("error") or "本地语音识别未完成")
                segments = result.get("segments") or []
                raw_text = "".join(str(seg["text"]).strip() for seg in segments)
                text, changes = clean_transcript(raw_text, self.transcript_replacements)
                display_segments = clean_transcript_segments(segments, self.transcript_replacements)
                if changes:
                    LOG.info("Transcript corrections chunk=%s changes=%s", job["id"], changes)
                status = "done" if text else "silent"
                self.store.db.execute("UPDATE speech_chunks SET status=?,text=?,segments=?,model=?,elapsed_seconds=?,completed_at=?,error=NULL WHERE id=?",(status,text,json.dumps(display_segments,ensure_ascii=False),result.get("model"),result.get("elapsed_seconds"),datetime.now(timezone.utc).isoformat(timespec="seconds"),job["id"]))
                self.store.db.commit()
                if text:  # LiveScope：推入事件总线（实时话术）
                    hub.publish_speech(job["room_id"], text, job["captured_at"], job["id"])
                self._remove_audio_file(job['audio_path'])
                self.last_errors.pop(job["room_id"],None)
            except asyncio.CancelledError:
                self.store.db.execute("UPDATE speech_chunks SET status='pending',attempts=MAX(0,attempts-1) WHERE id=? AND status='processing'",(job["id"],))
                self.store.db.commit()
                raise
            except Exception as exc:
                message = str(exc)[:300] or "本地转写超时，请重试"
                attempts=job['attempts']+1
                retry=attempts<MAX_ASR_ATTEMPTS
                message += '；自动重试中' if retry else '；已重试 3 次，片段保留，可手动重试'
                self.store.db.execute("UPDATE speech_chunks SET status=?,error=?,retry_after=? WHERE id=?",('pending' if retry else 'error',message,time.time()+min(60,15*attempts),job['id']))
                LOG.warning('ASR attempt failed chunk=%s attempt=%s retry=%s type=%s',job['id'],attempts,retry,type(exc).__name__)
                self.store.db.commit()
                if self.last_errors.get(job["room_id"]) != message and self.store.get(job["room_id"]):
                    self.store.event(job["room_id"],"transcription_error",message)
                self.last_errors[job["room_id"]] = message
                await self._kill_worker()
                await asyncio.sleep(2)
            finally:
                self.worker_context.reset(token)
                self.active_jobs.pop(index,None)
                self.active = next((item[0] for item in self.active_jobs.values()),None)
                self.active_since = min((item[1] for item in self.active_jobs.values()),default=None)
                self.heartbeat = time.monotonic()

    async def close(self):
        self.closed = True
        await self.audio.close()
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task,return_exceptions=True)
        for task in self.worker_tasks:
            task.cancel()
        if self.worker_tasks:
            await asyncio.gather(*self.worker_tasks,return_exceptions=True)
            self.worker_tasks.clear()
        await self._kill_worker()
        self.scan_marks.clear()
        await self.scan_async()  # Retain the flushed tail for the next service launch.
