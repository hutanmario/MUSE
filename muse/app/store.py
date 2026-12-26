"""PostgreSQL request lifecycle and owned upload storage; original data is immutable."""
from contextlib import contextmanager
from datetime import datetime,timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import tempfile
import uuid
import re
import numpy as np
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from comun import bdm
from muse.encoders import ROOT,file_sha
from muse.app.models import AppError

UPLOADS=Path(os.environ.get('MUSE_UPLOAD_DIR',ROOT/'date/muse-uploads')).resolve()


@contextmanager
def connection():
    with bdm.conectare() as conn:
        conn.row_factory=dict_row
        yield conn


class Store:
    def __init__(self):
        from muse.app.audio_store import AudioStorage
        from muse.app.exhibitions import Exhibitions
        UPLOADS.mkdir(parents=True,exist_ok=True)
        self.s3=bdm.client_s3();self.bucket=bdm.S3_BUCKET
        self.audio=AudioStorage(self)
        self.exhibitions=Exhibitions(self)

    def migrate(self,engine):
        receipt=engine.receipt;profile=receipt['profile'];records=engine.records
        with connection() as conn,conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(hashtextextended('muse-m04-migrate',0))")
            conn.execute((ROOT/'muse/app/schema.sql').read_text())
            row=conn.execute('SELECT * FROM muse.embedding_profile WHERE profile_id=%s',(profile['id'],)).fetchone()
            if row:
                if row['profile']!=profile or row['artifact_sha256']!=receipt['artifact_sha256']:
                    raise ValueError('EXISTING_EMBEDDING_PROFILE_CONFLICT')
            else:conn.execute('INSERT INTO muse.embedding_profile(profile_id,corpus_id,artifact_sha256,profile) VALUES(%s,%s,%s,%s)',
                    (profile['id'],receipt['corpus_id'],receipt['artifact_sha256'],Jsonb(profile)))
            stored=conn.execute('SELECT * FROM muse.art_embedding WHERE profile_id=%s',(profile['id'],)).fetchall()
            positions=engine.positions
            for row in stored:
                i=positions[row['artwork_id']];record=records[i]
                assert row['media_sha256']==record['media']['sha256'] and row['media_profile']==record['media']['profile']
                assert np.allclose(row['clip'],engine.C[i],atol=1e-7) and np.allclose(row['hsv'],engine.H[i],atol=1e-7)
            present={r['artwork_id'] for r in stored}
            with conn.cursor() as cur:
                cur.executemany('INSERT INTO muse.art_embedding(profile_id,artwork_id,media_profile,media_sha256,clip,hsv) VALUES(%s,%s,%s,%s,%s,%s)',
                    [(profile['id'],r['artwork_id'],r['media']['profile'],r['media']['sha256'],engine.C[i],engine.H[i].tolist())
                     for i,r in enumerate(records) if r['artwork_id'] not in present])
            existing={r['artwork_id']:r for r in conn.execute('SELECT artwork_id,title,artist FROM muse.art_search')}
            for r in records:
                if r['artwork_id'] in existing:
                    old=existing[r['artwork_id']]
                    assert (old['title'],old['artist'])==(r['title'],r['artist_display'])
                else:conn.execute('INSERT INTO muse.art_search(artwork_id,title,artist) VALUES(%s,%s,%s)',
                    (r['artwork_id'],r['title'],r['artist_display']))
            assert conn.execute('SELECT count(*) n FROM muse.art_embedding WHERE profile_id=%s',(profile['id'],)).fetchone()['n']==1500
            self.audio.migrate(conn,engine.audio)
            self.exhibitions.migrate(conn,engine)

    def leader(self):
        conn=bdm.conectare()
        if not conn.execute("SELECT pg_try_advisory_lock(hashtextextended('muse-m04-single-worker',0))").fetchone()[0]:
            conn.close();raise RuntimeError('Another MUSE API instance already owns the ML worker')
        return conn

    def recover(self):
        with connection() as conn:
            conn.execute("UPDATE muse.search_run SET status='QUEUED',stage='RECOVERED_AFTER_RESTART' WHERE status='RUNNING'")

    @staticmethod
    def locked_session(conn,identity):
        row=conn.execute('SELECT *,expires_at>now() live FROM muse.app_session WHERE session_id=%s FOR UPDATE',(identity,)).fetchone()
        if row is None:raise AppError('SESSION_NOT_FOUND','Sesiunea nu există.',404)
        if row['deleted_at'] or not row['live']:raise AppError('SESSION_DELETED','Sesiunea a expirat. Creează o sesiune nouă.',410)
        return row

    @staticmethod
    def revision(row,expected):
        if row['revision']!=expected:raise AppError('STALE_REVISION','Sesiunea a fost modificată. Reîncarcă starea curentă.',409)

    @staticmethod
    def obsolete(conn,identity):
        conn.execute("UPDATE muse.search_run SET status='STALE',stage='SUPERSEDED',finished_at=coalesce(finished_at,now()) "
            "WHERE session_id=%s AND status IN ('QUEUED','RUNNING','SUCCEEDED')",(identity,))

    def create_session(self):
        with connection() as conn:
            return conn.execute('INSERT INTO muse.app_session(session_id) VALUES(%s) RETURNING *',(uuid.uuid4(),)).fetchone()

    def session(self,identity):
        with connection() as conn,conn.transaction():
            row=self.locked_session(conn,identity)
            row.pop('live',None)
            row['runs']=conn.execute('SELECT run_id,revision,status,stage,error,created_at FROM muse.search_run '
                                    'WHERE session_id=%s ORDER BY created_at DESC LIMIT 30',(identity,)).fetchall()
            if row['active_upload_id']:
                upload=conn.execute('SELECT upload_id,width,height,profile,sha256 FROM muse.app_upload WHERE upload_id=%s',
                    (row['active_upload_id'],)).fetchone();row['upload']=upload
            if row.get('active_audio_id'):row['audio']=self.audio.metadata(conn,row['active_audio_id'])
            return row

    def upload(self,identity,upload_id):
        with connection() as conn,conn.transaction():
            self.locked_session(conn,identity)
            row=conn.execute('SELECT * FROM muse.app_upload WHERE session_id=%s AND upload_id=%s',(identity,upload_id)).fetchone()
            if row is None:raise AppError('INVALID_MEDIA','Fotografia nu aparține acestei sesiuni.',404)
            return row

    @staticmethod
    def upload_path(row):
        path=(UPLOADS/row['local_path']).resolve()
        if not path.is_relative_to(UPLOADS) or not path.is_file():raise AppError('INVALID_MEDIA','Fotografia sesiunii nu mai este disponibilă.',404)
        if file_sha(path)!=row['sha256']:raise AppError('INVALID_MEDIA','Integritatea fotografiei nu poate fi confirmată.')
        return path

    def add_upload(self,identity,expected,raw,source_sha,source_bytes,width,height):
        upload_id=uuid.uuid4();relative=Path(str(identity))/(str(upload_id)+'.png')
        path=UPLOADS/relative;key='muse/uploads/'+relative.as_posix();created=False
        try:
            with connection() as conn,conn.transaction():
                row=self.locked_session(conn,identity);self.revision(row,expected)
                path.parent.mkdir(mode=0o700,exist_ok=True)
                with path.open('xb') as file:file.write(raw)
                path.chmod(0o600);created=True
                self.s3.put_object(Bucket=self.bucket,Key=key,Body=raw,ContentType='image/png')
                conn.execute('INSERT INTO muse.app_upload(upload_id,session_id,source_sha256,sha256,source_bytes,bytes,width,height,local_path,s3_key,profile) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',(upload_id,identity,source_sha,hashlib.sha256(raw).hexdigest(),source_bytes,
                    len(raw),width,height,str(relative),key,'muse-upload-rgb-png-v1'))
                self.obsolete(conn,identity)
                conn.execute('UPDATE muse.app_session SET revision=revision+1,active_upload_id=%s,current_run_id=NULL WHERE session_id=%s',(upload_id,identity))
                return {'upload_id':str(upload_id),'revision':expected+1,'width':width,'height':height,
                    'profile':'muse-upload-rgb-png-v1','image_url':f'/api/sessions/{identity}/uploads/{upload_id}/image'}
        except BaseException:
            if created:
                path.unlink(missing_ok=True)
                try:self.s3.delete_object(Bucket=self.bucket,Key=key)
                except Exception:
                    pending=UPLOADS/'.pending-delete';pending.mkdir(mode=0o700,exist_ok=True)
                    (pending/(str(upload_id)+'.json')).write_text(json.dumps({'s3_key':key}))
            raise

    def enqueue(self,identity,request,receipt):
        request_id=uuid.uuid4();run_id=uuid.uuid4()
        with connection() as conn,conn.transaction():
            row=self.locked_session(conn,identity);self.revision(row,request.revision)
            if request.upload_id:
                upload=conn.execute('SELECT * FROM muse.app_upload WHERE session_id=%s AND upload_id=%s',(identity,request.upload_id)).fetchone()
                if not upload:raise AppError('INVALID_MEDIA','Fotografia nu aparține sesiunii.')
                if request.region:
                    x1,y1,x2,y2=request.region
                    if not(0<=x1<x2<=upload['width'] and 0<=y1<y2<=upload['height']):
                        raise AppError('INVALID_REGION','Regiunea trebuie să fie în interiorul fotografiei orientate.')
            self.audio.validate_request(conn,identity,request)
            new=row['revision']+1;self.obsolete(conn,identity)
            conn.execute('INSERT INTO muse.search_request(request_id,session_id,revision,config,corpus_id,corpus_sha256,profile_id) VALUES(%s,%s,%s,%s,%s,%s,%s)',
                (request_id,identity,new,Jsonb(request.model_dump(mode='json')),receipt['corpus_id'],receipt['profile']['manifest_sha256'],receipt['profile']['id']))
            conn.execute("INSERT INTO muse.search_run(run_id,request_id,session_id,revision,status,stage) VALUES(%s,%s,%s,%s,'QUEUED','QUEUED')",(run_id,request_id,identity,new))
            conn.execute('UPDATE muse.app_session SET revision=%s,current_run_id=%s WHERE session_id=%s',(new,run_id,identity))
        return {'run_id':str(run_id),'revision':new,'status':'QUEUED'}

    def queue_upload_cleanup(self,row):
        """Persist before SQL removal so an interrupted deletion can be retried."""
        relative=f"{row['session_id']}/{row['upload_id']}.png"
        if row['s3_key']!='muse/uploads/'+relative or row['local_path']!=relative:
            raise ValueError('UNSAFE_UPLOAD_DELETE')
        pending=UPLOADS/'.pending-delete';pending.mkdir(mode=0o700,exist_ok=True)
        target=pending/(str(row['upload_id'])+'.json')
        with tempfile.NamedTemporaryFile(mode='w',dir=pending,prefix='.delete-',delete=False) as file:
            json.dump({'s3_key':row['s3_key'],'local_path':relative},file)
            file.flush();os.fsync(file.fileno());temporary=Path(file.name)
        temporary.replace(target)
        directory=os.open(pending,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)
        return target

    def cleanup_upload_receipt(self,receipt):
        try:value=json.loads(receipt.read_text())
        except FileNotFoundError:return True # another cleanup completed it
        key=value['s3_key']
        match=re.fullmatch(r'muse/uploads/([0-9a-f-]{36})/([0-9a-f-]{36})\.png',key)
        if not match:raise ValueError('UNSAFE_PENDING_UPLOAD_DELETE')
        session_id,upload_id=map(uuid.UUID,match.groups())
        relative=f'{session_id}/{upload_id}.png'
        if key!='muse/uploads/'+relative or receipt.name!=str(upload_id)+'.json':
            raise ValueError('UNSAFE_PENDING_UPLOAD_DELETE')
        if 'local_path' in value and value['local_path']!=relative:
            raise ValueError('UNSAFE_PENDING_UPLOAD_DELETE')
        # A receipt may be visible before the deleting transaction commits.
        # Never remove files still referenced by an upload row.
        with connection() as conn:
            if conn.execute('SELECT 1 FROM muse.app_upload WHERE upload_id=%s',(upload_id,)).fetchone():
                return False
        path=(UPLOADS/relative).resolve()
        if not path.is_relative_to(UPLOADS/str(session_id)):
            raise ValueError('UNSAFE_PENDING_UPLOAD_DELETE')
        self.s3.delete_object(Bucket=self.bucket,Key=key)
        if 'local_path' in value:path.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        return True

    def delete_upload(self,identity,upload_id,expected):
        with connection() as conn,conn.transaction():
            session=self.locked_session(conn,identity);self.revision(session,expected)
            row=conn.execute('SELECT * FROM muse.app_upload WHERE session_id=%s AND upload_id=%s',
                             (identity,upload_id)).fetchone()
            if row is None:raise AppError('INVALID_MEDIA','Fotografia nu aparține acestei sesiuni sau a fost ștearsă.',404)
            receipt=self.queue_upload_cleanup(row)
            self.exhibitions.invalidate(conn,identity,'upload_id',upload_id)
            self.obsolete(conn,identity)
            # Clear saved query vectors/results and prevent a worker already
            # encoding the photograph from republishing them after deletion.
            conn.execute("UPDATE muse.search_run SET status='CANCELLED',stage='PHOTO_DELETED',result=NULL,error=%s,"
                "finished_at=coalesce(finished_at,now()) WHERE request_id IN "
                "(SELECT request_id FROM muse.search_request WHERE session_id=%s AND config->>'upload_id'=%s)",
                (Jsonb({'code':'MEDIA_DELETED','message':'Fotografia acestei căutări a fost ștearsă.'}),identity,str(upload_id)))
            conn.execute("UPDATE muse.search_request SET config=(config-'upload_id'-'region')||%s "
                "WHERE session_id=%s AND config->>'upload_id'=%s",
                (Jsonb({'photo_deleted':True}),identity,str(upload_id)))
            conn.execute('UPDATE muse.app_session SET revision=revision+1,current_run_id=NULL,'
                'active_upload_id=CASE WHEN active_upload_id=%s THEN NULL ELSE active_upload_id END WHERE session_id=%s',
                (upload_id,identity))
            conn.execute('DELETE FROM muse.app_upload WHERE upload_id=%s AND session_id=%s',(upload_id,identity))
        try:removed=self.cleanup_upload_receipt(receipt)
        except Exception:
            logging.getLogger('muse').exception('Upload cleanup pending: %s',upload_id);removed=False
        return {'upload_id':str(upload_id),'revision':expected+1,'deleted':True,'cleanup_pending':not removed}

    def next_job(self):
        with connection() as conn,conn.transaction():
            row=conn.execute("SELECT r.*,q.config FROM muse.search_run r JOIN muse.search_request q USING(request_id) "
                "WHERE r.status='QUEUED' ORDER BY r.created_at FOR UPDATE OF r SKIP LOCKED LIMIT 1").fetchone()
            if not row:return None
            conn.execute("UPDATE muse.search_run SET status='RUNNING',stage='PREPARING',started_at=now(),attempts=attempts+1 WHERE run_id=%s",(row['run_id'],))
            return row

    def stage(self,run_id,stage):
        with connection() as conn:conn.execute("UPDATE muse.search_run SET stage=%s WHERE run_id=%s AND status='RUNNING'",(stage,run_id))

    def current(self,job):
        with connection() as conn:
            row=conn.execute('SELECT revision,current_run_id,deleted_at,expires_at>now() live FROM muse.app_session WHERE session_id=%s',(job['session_id'],)).fetchone()
            return row and not row['deleted_at'] and row['live'] and row['revision']==job['revision'] and row['current_run_id']==job['run_id']

    def finish(self,job,result=None,error=None):
        with connection() as conn,conn.transaction():
            row=conn.execute('SELECT *,expires_at>now() live FROM muse.app_session WHERE session_id=%s FOR UPDATE',(job['session_id'],)).fetchone()
            current=row and not row['deleted_at'] and row['live'] and row['revision']==job['revision'] and row['current_run_id']==job['run_id']
            saved_config=conn.execute('SELECT config FROM muse.search_request WHERE request_id=%s',
                                      (job['request_id'],)).fetchone()['config']
            state=('FAILED' if error else 'SUCCEEDED') if current else 'STALE'
            if row is None or row['deleted_at'] or not row['live']:
                state='CANCELLED';result=None;error={'code':'SESSION_DELETED','message':'Sesiunea a expirat.'}
            elif saved_config.get('photo_deleted') or saved_config.get('audio_deleted'):
                state='CANCELLED';result=None
                error={'code':'AUDIO_DELETED','message':'Audio acestei căutări a fost șters.'} if saved_config.get('audio_deleted') else {'code':'MEDIA_DELETED','message':'Fotografia acestei căutări a fost ștearsă.'}
            conn.execute('UPDATE muse.search_run SET status=%s,stage=%s,result=%s,error=%s,finished_at=now() WHERE run_id=%s',
                (state,state,Jsonb(result) if result else None,Jsonb(error) if error else None,job['run_id']))

    def run(self,identity,run_id):
        with connection() as conn,conn.transaction():
            session=self.locked_session(conn,identity)
            row=conn.execute('SELECT r.*,q.config,q.corpus_id,q.corpus_sha256,q.profile_id FROM muse.search_run r '
                'JOIN muse.search_request q USING(request_id) WHERE r.session_id=%s AND r.run_id=%s',(identity,run_id)).fetchone()
            if not row:raise AppError('RUN_NOT_FOUND','Căutarea nu există în sesiune.',404)
            row['is_current']=row['revision']==session['revision'] and row['run_id']==session['current_run_id']
            if not row['is_current'] and row['status']=='SUCCEEDED':row['status']='STALE'
            return row

    def metadata_search(self,text,identities):
        with connection() as conn:
            return [(r['artwork_id'],float(r['score'])) for r in conn.execute("SELECT artwork_id,ts_rank_cd(document,websearch_to_tsquery('simple',%s)) score "
                "FROM muse.art_search WHERE artwork_id=ANY(%s) AND document@@websearch_to_tsquery('simple',%s) ORDER BY score DESC,artwork_id",(text,identities,text))]

    def erase_session(self,conn,identity,reason):
        """The caller holds the session row lock. Receipts precede SQL scrubbing."""
        receipts=[]
        for row in conn.execute('SELECT * FROM muse.app_upload WHERE session_id=%s',(identity,)):
            receipts.append(('photo',self.queue_upload_cleanup(row)))
        for row in conn.execute('SELECT * FROM muse.audio_upload WHERE session_id=%s',(identity,)):
            receipts.append(('audio',self.audio.queue_cleanup(row)))
        self.exhibitions.invalidate(conn,identity)
        conn.execute('DELETE FROM muse.app_upload WHERE session_id=%s',(identity,))
        conn.execute('DELETE FROM muse.audio_upload WHERE session_id=%s',(identity,))
        conn.execute('UPDATE muse.app_session SET deleted_at=now(),revision=revision+1,current_run_id=NULL,'
                     'active_upload_id=NULL,active_audio_id=NULL WHERE session_id=%s',(identity,))
        conn.execute('UPDATE muse.search_request SET config=%s WHERE session_id=%s',(Jsonb({'session_deleted':True,'reason':reason}),identity))
        conn.execute("UPDATE muse.search_run SET status='CANCELLED',stage=%s,result=NULL,error=%s,finished_at=coalesce(finished_at,now()) "
                     'WHERE session_id=%s',(reason,Jsonb({'code':'SESSION_DELETED','message':'Sesiunea a fost ștearsă sau a expirat.'}),identity))
        return receipts

    def cleanup_session_receipts(self,receipts):
        complete=True
        for kind,path in receipts:
            try:complete=(self.audio.cleanup(path) if kind=='audio' else self.cleanup_upload_receipt(path)) and complete
            except Exception:
                logging.getLogger('muse').exception('Session media cleanup pending: %s',path.name);complete=False
        return complete

    def delete_session(self,identity,expected):
        with connection() as conn,conn.transaction():
            row=self.locked_session(conn,identity);self.revision(row,expected)
            receipts=self.erase_session(conn,identity,'SESSION_DELETED')
        return {'deleted':True,'revision':expected+1,'cleanup_pending':not self.cleanup_session_receipts(receipts)}

    def expire(self):
        # A failing earlier physical deletion must not delay SQL expiry of
        # other sessions. Each receipt is retried independently after commit.
        pending=[]
        from muse.app.audio_store import AUDIO_UPLOADS
        for kind,root in [('photo',UPLOADS),('audio',AUDIO_UPLOADS)]:
            directory=root/'.pending-delete'
            if directory.exists():pending.extend((kind,path) for path in directory.glob('*.json'))
        self.cleanup_session_receipts(pending)
        receipts=[]
        with connection() as conn,conn.transaction():
            sessions=conn.execute('SELECT session_id FROM muse.app_session WHERE expires_at<=now() AND deleted_at IS NULL FOR UPDATE SKIP LOCKED').fetchall()
            for row in sessions:
                receipts.extend(self.erase_session(conn,row['session_id'],'SESSION_EXPIRED'))
        self.cleanup_session_receipts(receipts)
