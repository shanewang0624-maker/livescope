"""Explicit, scoped permanent deletion of application-owned broadcast material.

Preflight every path before touching files; retain database ownership on an IO
failure so the same operation can be retried. Never recurse through directories.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


def migrate_artifacts(db):
    db.execute('CREATE TABLE IF NOT EXISTS archive_artifacts (broadcast_id TEXT NOT NULL,path TEXT NOT NULL,kind TEXT NOT NULL,PRIMARY KEY(broadcast_id,path))')
    db.execute('CREATE TABLE IF NOT EXISTS clip_cache_owners (cache_key TEXT NOT NULL,broadcast_id TEXT NOT NULL,PRIMARY KEY(cache_key,broadcast_id))')
    db.commit()


def track_artifact(store, sid, path, kind):
    store.db.execute('INSERT OR IGNORE INTO archive_artifacts VALUES(?,?,?)',(sid,str(Path(path).absolute()),kind))
    store.db.commit()


def references(value, speech_ids):
    if isinstance(value,dict):
        for key,item in value.items():
            if key in ('speech_id','start_id','end_id') and type(item) is int and item in speech_ids:return True
            if key in ('speech_ids','evidence_ids') and isinstance(item,list) and any(type(i) is int and i in speech_ids for i in item):return True
            if references(item,speech_ids):return True
    elif isinstance(value,list):return any(references(item,speech_ids) for item in value)
    return False


def record_ids(archive,sid):
    ids=archive.member_ids(sid,deleted=None)
    rows=[]
    for key in ids:
        row=archive.db.execute('SELECT * FROM broadcasts WHERE id=?',(key,)).fetchone()
        if not row:raise KeyError(sid)
        rows.append(dict(row))
    return rows


class DeletePlan:
    def __init__(self,store,archive,sid):
        self.store,self.db,self.sid=store,store.db,sid
        self.records=record_ids(archive,sid)
        self.ids=[r['id'] for r in self.records]
        self.targets=set([sid,*self.ids])
        from archive import dt
        for row in self.records:
            if row['legacy']:self.targets.add('history-'+row['room_id']+'-'+dt(row['first_seen']).astimezone().strftime('%Y%m%d'))
        self.targets=sorted(self.targets)
        self.files={};self.directories=set();self.cache_keys=set();self.backups={}
        self.data=store.data_dir.resolve()
        self.roots=[self.data,(store.data_dir/'clips').resolve(),(store.data_dir/'exports').resolve()]
        configured=store.setting('recording_dir')
        if configured:self.roots.append(Path(configured).resolve())
        self.speech=self.rows('speech_chunks')
        self.speech_ids={r['id'] for r in self.speech}
        self.media=self.rows('media_assets')
        self.runs=self.rows('recording_runs')
        self.jobs=self.rows('llm_analysis_jobs')
        self.clips=self.rows('clips')
        # Include clips linked to this recording even when a legacy UI used a group ID.
        for row in self.media:
            for clip in self.db.execute('SELECT * FROM clips WHERE media_id=?',(row['id'],)):
                if clip['broadcast_id'] not in self.targets:raise ValueError('本场录像被另一场切片引用，请先处理该切片，未执行删除')
        for run in self.runs:
            # A former custom recording root is allowed only for the exact app-created run.
            for key in ('folder','output_folder'):
                if not run.get(key):continue
                p=Path(run[key]).absolute()
                if p.name==run['id'] and p.parent.name.endswith('_'+run['broadcast_id']) and p.parent.parent.name.endswith('_'+run['room_id']):
                    self.roots.append(p.parent.parent.parent.resolve())
        for row in self.speech:self.add_file(row['audio_path'],'audio',suffixes={'.wav'})
        for row in self.media:
            self.add_file(row['path'],'video',suffixes={'.ts','.mp4'})
            if row['mp4_path']:self.add_file(row['mp4_path'],'video',suffixes={'.mp4'})
        for row in self.clips:
            if not re.fullmatch(r'[A-Za-z0-9_-]+',row['id']):raise ValueError('切片编号无效，未执行删除')
            for suffix in ('.mp4','.partial.mp4'):self.add_file(store.data_dir/'clips'/(row['id']+suffix),'clips')
        self.collect_audio_sessions()
        self.collect_runs()
        self.collect_reports()
        self.check_shared_paths()
        self.collect_backups()
        self.counts={
            'broadcasts':len(self.ids),'speech':len(self.speech),'chat':len(self.rows('chat_messages')),
            'reports':len(self.jobs)+len(self.rows('archive_analyses')),'recordings':len(self.media),
            'audio_files':sum(p.suffix=='.wav' for p in self.files),'clips':len(self.clips),'files':len(self.files),'bytes':sum(f['size'] for f in self.files.values()),'backups':len(self.backups)}
        payload=[self.targets,self.counts,sorted((str(p),v['identity']) for p,v in self.files.items()),sorted(self.cache_keys),sorted((str(p),v) for p,v in self.backups.items())]
        self.token=hashlib.sha256(json.dumps(payload,sort_keys=True).encode()).hexdigest()

    def rows(self,table):
        marks=','.join('?' for _ in self.targets)
        return [dict(r) for r in self.db.execute(f'SELECT * FROM {table} WHERE broadcast_id IN ({marks})',self.targets)]

    def checked_path(self,value):
        p=Path(value)
        if not p.is_absolute():raise ValueError('关联文件路径不是绝对路径，未执行删除')
        p=p.absolute();resolved=p.resolve()
        roots=[r for r in self.roots if resolved!=r and resolved.is_relative_to(r)]
        if not roots:raise ValueError('关联文件超出工作台管理目录，未执行删除')
        root=max(roots,key=lambda r:len(r.parts))
        # Top-level configured compatibility links are resolved once. Below an
        # owned root, refuse symlinks/junctions instead of following them.
        for part in [p,*p.parents]:
            if part.resolve()==root:break
            if part.is_symlink() or (hasattr(part,'is_junction') and part.is_junction()):
                raise ValueError('关联文件包含链接或目录连接，未执行删除')
        return resolved

    def add_file(self,value,kind,suffixes=None):
        if not value:return
        p=self.checked_path(value)
        if suffixes and p.suffix.lower() not in suffixes:raise ValueError('关联文件类型异常，未执行删除')
        if not p.exists():return
        info=p.lstat()
        if not stat.S_ISREG(info.st_mode):raise ValueError('关联路径不是普通文件，未执行删除')
        self.files[p]={'kind':kind,'size':info.st_size,'identity':[info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]}

    def collect_folder(self,folder,pattern,kind):
        p=self.checked_path(folder)
        if not p.exists():return
        if not p.is_dir():raise ValueError('场次资料目录异常，未执行删除')
        for f in p.iterdir():
            if re.fullmatch(pattern,f.name):self.add_file(f,kind)
        self.directories.add(p)

    def collect_audio_sessions(self):
        base=self.store.data_dir/'transcription-audio'
        pairs={(r['room_id'],r['session_id']) for r in self.speech}
        candidates={Path(r['audio_path']).parent for r in self.speech}
        rooms={r['room_id'] for r in self.records}
        for rid in rooms:
            if re.fullmatch(r'[A-Za-z0-9_-]+',rid):
                for p in (base/rid).glob('*/session.json'):candidates.add(p.parent)
        for folder in candidates:
            if not folder.resolve().is_relative_to(base.resolve()):continue
            checked=self.checked_path(folder/'session.json')
            if not checked.is_file():continue
            try:meta=json.loads(checked.read_text(encoding='utf-8'))
            except (OSError,ValueError):raise ValueError('录音归属文件损坏，未执行删除') from None
            if meta.get('broadcast_id') in self.ids or (meta.get('room_id'),meta.get('session_id')) in pairs:
                self.collect_folder(folder,r'(session\.json|segments\.csv|chunk-\d+\.wav)','audio')

    def collect_runs(self):
        for run in self.runs:
            if not re.fullmatch(r'[A-Za-z0-9_-]+',run['id']):raise ValueError('录像编号异常，未执行删除')
            folders={run['folder'],run.get('output_folder'),str(self.store.data_dir/'recording-sources'/run['id'])}
            for folder in filter(None,folders):
                p=self.checked_path(folder)
                if p.name!=run['id']:raise ValueError('录像目录与场次编号不一致，未执行删除')
                self.collect_folder(p,r'(recording\.json|segments\.csv|part-\d+\.(ts|mp4|converting\.mp4))(.copying)?','video')

    def collect_reports(self):
        job_ids={r['id'] for r in self.jobs}
        for row in self.rows('archive_artifacts'):
            self.add_file(row['path'],row['kind'])
            if Path(row['path']).parent==(self.store.data_dir/'analysis-parts'):
                self.add_file(Path(row['path']).with_suffix('.tmp'),'reports')
        for name in ('analysis-drafts','analysis-parts'):
            folder=self.store.data_dir/name
            for p in folder.glob('*'):
                if p.suffix not in ('.json','.tmp'):continue
                owned=any(p.name==job+'.json' or p.name.startswith(job+'-part-') for job in job_ids)
                if not owned:
                    checked=self.checked_path(p)
                    if not checked.is_file():continue
                    try:owned=references(json.loads(checked.read_text(encoding='utf-8')),self.speech_ids)
                    except (OSError,ValueError):continue
                if owned:
                    self.add_file(p,'reports')
                    if name=='analysis-parts' and p.suffix=='.json':self.add_file(p.with_suffix('.tmp'),'reports')
        # Previously saved exports carry stable broadcast/job IDs in their names.
        # Walk only real directories, never descend into unknown links.
        export_root=(self.store.data_dir/'exports').resolve()
        if export_root.exists():
            for folder,dirs,files in os.walk(export_root,followlinks=False):
                dirs[:]=[n for n in dirs if not (Path(folder)/n).is_symlink() and not (hasattr(Path(folder)/n,'is_junction') and (Path(folder)/n).is_junction())]
                for name in files:
                    if Path(name).suffix.lower() not in ('.json','.md','.txt','.pdf','.docx','.srt','.vtt'):continue
                    if any(re.search(r'(?<![A-Za-z0-9])'+re.escape(key)+r'(?![A-Za-z0-9])',name) for key in self.targets+sorted(job_ids)):
                        self.add_file(Path(folder)/name,'reports')
        marks=','.join('?' for _ in self.targets)
        self.cache_keys={r[0] for r in self.db.execute(f'SELECT cache_key FROM clip_cache_owners WHERE broadcast_id IN ({marks})',self.targets)}
        for row in self.db.execute('SELECT cache_key,payload FROM clip_scan_parts'):
            try:
                if references(json.loads(row['payload']),self.speech_ids):self.cache_keys.add(row['cache_key'])
            except ValueError:continue

    def check_shared_paths(self):
        marks=','.join('?' for _ in self.targets)
        for table,columns in [('speech_chunks',['audio_path']),('media_assets',['path','mp4_path']),('archive_artifacts',['path'])]:
            for row in self.db.execute(f'SELECT {",".join(columns)} FROM {table} WHERE broadcast_id IS NULL OR broadcast_id NOT IN ({marks})',self.targets):
                for value in row:
                    if value and Path(value).resolve() in self.files:
                        raise ValueError('本场与其他场次共用文件，未执行删除；请先拆分共用资料')
        for row in self.db.execute(f'SELECT folder,output_folder FROM recording_runs WHERE broadcast_id NOT IN ({marks})',self.targets):
            if any(value and Path(value).resolve() in self.directories for value in row):
                raise ValueError('本场与其他场次共用录像目录，未执行删除')

    def collect_backups(self):
        marks=','.join('?' for _ in self.targets)
        for value in (self.store.data_dir/'backups').glob('*.sqlite3'):
            path=self.checked_path(value)
            try:
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as db:
                    tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if 'broadcasts' not in tables:continue
                    if not db.execute(f'SELECT 1 FROM broadcasts WHERE id IN ({marks}) LIMIT 1',self.targets).fetchone():continue
            except sqlite3.Error:raise ValueError('本机维护备份无法核对，请检查 backups 目录后重试') from None
            info=path.stat();self.backups[path]=[info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]

    def purge_database(self,db):
        """Scrub only this scope, including older schema snapshots, without copying."""
        tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        marks=','.join('?' for _ in self.targets)
        keys=set(self.cache_keys)
        speech_ids=set(self.speech_ids)
        if 'speech_chunks' in tables and 'broadcast_id' in {r[1] for r in db.execute('PRAGMA table_info(speech_chunks)')}:
            speech_ids.update(r[0] for r in db.execute(f'SELECT id FROM speech_chunks WHERE broadcast_id IN ({marks})',self.targets))
        if 'clip_cache_owners' in tables:
            keys.update(r[0] for r in db.execute(f'SELECT cache_key FROM clip_cache_owners WHERE broadcast_id IN ({marks})',self.targets))
        if 'clip_scan_parts' in tables:
            for key,payload in db.execute('SELECT cache_key,payload FROM clip_scan_parts'):
                try:
                    if references(json.loads(payload),speech_ids):keys.add(key)
                except ValueError:continue
        db.execute('PRAGMA secure_delete=ON')
        with db:
            for key in keys:
                for table in ('clip_cache_owners','clip_scan_parts'):
                    if table in tables:db.execute(f'DELETE FROM {table} WHERE cache_key=?',(key,))
            for table in ('archive_artifacts','chat_messages','chat_connections','speech_chunks','observations','archive_gaps','archive_analyses','llm_analysis_jobs','clips','clip_scans','recording_runs','media_assets','clip_cache_owners','product_speech_confirmations','chat_response_confirmations','calibration_truth','analysis_experiment_results'):
                if table in tables and 'broadcast_id' in {r[1] for r in db.execute(f'PRAGMA table_info({table})')}:
                    db.execute(f'DELETE FROM {table} WHERE broadcast_id IN ({marks})',self.targets)
            for sid in self.ids:db.execute('DELETE FROM broadcasts WHERE id=?',(sid,))
        db.execute('PRAGMA wal_checkpoint(TRUNCATE)')

    def public(self):
        return {'permanent':True,'recoverable':False,'token':self.token,'counts':self.counts,
                'name':self.records[0]['name'],'first_seen':min(r['first_seen'] for r in self.records),
                'last_seen':max(r['last_seen'] for r in self.records)}

    def execute(self):
        # Synchronous by design: no task may start between idle guard and deletion.
        removed=0
        try:
            for path,meta in self.files.items():
                checked=self.checked_path(path)
                info=checked.stat()
                if [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]!=meta['identity']:
                    raise ValueError('文件在确认后发生变化，请刷新后重新确认')
            for path,identity in self.backups.items():
                checked=self.checked_path(path);info=checked.stat()
                if [info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns]!=identity:
                    raise ValueError('本机备份在确认后发生变化，请重新确认')
            for path in self.backups:
                with closing(sqlite3.connect(path.as_uri()+'?mode=rw',uri=True,timeout=1)) as db:
                    self.purge_database(db)
                    db.execute('VACUUM')
            for path in self.files:
                path.unlink();removed+=1
        except (OSError,ValueError,sqlite3.Error) as exc:
            raise ValueError(f'尚未完成永久删除：已清理 {removed} 个文件，场次记录仍保留以便重试。请关闭占用文件的播放器、确认目录可访问后重试。') from exc
        # No recycle copies or per-deletion backups. Wipe freed SQLite cells too.
        self.purge_database(self.db)
        for folder in sorted(self.directories,key=lambda p:len(p.parts),reverse=True):
            try:folder.rmdir()  # Empty, known run/session directories only.
            except OSError:pass
        return {'deleted':True,'permanent':True,'recoverable':False,'media_preserved':False,'count':len(self.ids),'files_deleted':removed,'bytes_deleted':self.counts['bytes'],'backups_cleaned':len(self.backups)}
