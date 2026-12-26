"""Owned audio uploads and durable cleanup, using the existing session lock."""
import json
import logging
import os
from pathlib import Path
import re
import tempfile
import uuid
from psycopg.types.json import Jsonb
from muse.encoders import ROOT,file_sha
from muse.app.audio import segment_frames
from muse.app.models import AppError
from muse.app.store import connection

AUDIO_UPLOADS=Path(os.environ.get('MUSE_AUDIO_UPLOAD_DIR',ROOT/'date/muse-audio-uploads')).resolve()


class AudioStorage:
    def __init__(self,store):
        self.store=store;AUDIO_UPLOADS.mkdir(parents=True,exist_ok=True)
        # Verify actual creation rather than reporting readiness with a
        # root-owned host bind that cannot accept a user's audio.
        with tempfile.TemporaryFile(dir=AUDIO_UPLOADS):pass

    def migrate(self,conn,channel):
        conn.execute((ROOT/'muse/app/schema_audio.sql').read_text())
        old=conn.execute('SELECT * FROM muse.audio_processing_profile WHERE profile_id=%s',
                         (channel.profile['id'],)).fetchone()
        if old:
            if old['sha256']!=channel.profile_sha or old['profile']!=channel.profile:
                raise ValueError('EXISTING_AUDIO_PROFILE_CONFLICT')
        else:conn.execute('INSERT INTO muse.audio_processing_profile(profile_id,sha256,profile) VALUES(%s,%s,%s)',
                          (channel.profile['id'],channel.profile_sha,Jsonb(channel.profile)))

    @staticmethod
    def metadata(conn,upload_id):
        return conn.execute('SELECT upload_id,format,rate,channels,frames,frames::float8/rate duration_s '
                            'FROM muse.audio_upload WHERE upload_id=%s',(upload_id,)).fetchone()

    def upload(self,identity,upload_id):
        with connection() as conn,conn.transaction():
            session=self.store.locked_session(conn,identity)
            row=conn.execute('SELECT * FROM muse.audio_upload WHERE session_id=%s AND upload_id=%s',
                             (identity,upload_id)).fetchone()
            if row is None:raise AppError('INVALID_AUDIO','Audio nu aparține acestei sesiuni sau a fost șters.',404)
            row['expires_at']=session['expires_at'];return row

    @staticmethod
    def path(row):
        expected=f"{row['session_id']}/{row['upload_id']}."+('wav' if row['format']=='WAV' else 'mp3')
        if row['local_path']!=expected:raise AppError('INVALID_AUDIO','Calea fișierului audio nu poate fi verificată.')
        path=(AUDIO_UPLOADS/expected).resolve()
        if not path.is_relative_to(AUDIO_UPLOADS/str(row['session_id'])) or not path.is_file():
            raise AppError('INVALID_AUDIO','Fișierul audio nu mai este disponibil.',404)
        if path.stat().st_size!=row['bytes'] or file_sha(path)!=row['sha256']:
            raise AppError('INVALID_AUDIO','Integritatea fișierului audio nu poate fi confirmată.')
        return path

    def add(self,identity,expected,raw,meta):
        upload_id=uuid.uuid4();relative=f"{identity}/{upload_id}.{meta['extension']}"
        row={'upload_id':upload_id,'session_id':identity,'local_path':relative,
             's3_key':'muse/uploads/'+relative,'format':meta['format']}
        path=AUDIO_UPLOADS/relative;created=False
        try:
            with connection() as conn,conn.transaction():
                session=self.store.locked_session(conn,identity);self.store.revision(session,expected)
                path.parent.mkdir(mode=0o700,exist_ok=True)
                with path.open('xb') as file:
                    created=True;path.chmod(0o600);file.write(raw);file.flush();os.fsync(file.fileno())
                self.store.s3.put_object(Bucket=self.store.bucket,Key=row['s3_key'],Body=raw,ContentType=meta['media_type'])
                conn.execute('INSERT INTO muse.audio_upload(upload_id,session_id,sha256,bytes,format,rate,channels,frames,local_path,s3_key,media_type) '
                    'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)',
                    (upload_id,identity,meta['sha256'],meta['bytes'],meta['format'],meta['rate'],meta['channels'],meta['frames'],
                     relative,row['s3_key'],meta['media_type']))
                self.store.obsolete(conn,identity)
                conn.execute('UPDATE muse.app_session SET revision=revision+1,active_audio_id=%s,current_run_id=NULL WHERE session_id=%s',
                             (upload_id,identity))
                return {'upload_id':str(upload_id),'revision':expected+1,'format':meta['format'],
                    'rate':meta['rate'],'channels':meta['channels'],'duration_s':meta['duration_s'],
                    'frames':meta['frames'],'source_sha256':meta['sha256'],
                    'audio_url':f'/api/sessions/{identity}/audio/{upload_id}/file'}
        except BaseException:
            if created:
                receipt=self.queue_cleanup(row)
                try:self.cleanup(receipt)
                except Exception:logging.getLogger('muse').exception('Audio upload rollback cleanup pending: %s',upload_id)
            raise

    def validate_request(self,conn,identity,request):
        if request.beta==0:return
        row=conn.execute('SELECT * FROM muse.audio_upload WHERE session_id=%s AND upload_id=%s',
                         (identity,request.audio_id)).fetchone()
        if not row:raise AppError('INVALID_AUDIO','Audio nu aparține sesiunii.')
        segment_frames(row,request.audio_start,request.audio_end)

    def cache_if_live(self,identity,upload_id,callback):
        with connection() as conn,conn.transaction():
            self.store.locked_session(conn,identity)
            if conn.execute('SELECT 1 FROM muse.audio_upload WHERE session_id=%s AND upload_id=%s',
                            (identity,upload_id)).fetchone():callback()

    @staticmethod
    def live_uploads():
        with connection() as conn:
            return {(str(r['session_id']),str(r['upload_id'])) for r in conn.execute(
                'SELECT a.session_id,a.upload_id FROM muse.audio_upload a JOIN muse.app_session s USING(session_id) '
                'WHERE s.deleted_at IS NULL AND s.expires_at>now()')}

    @staticmethod
    def queue_cleanup(row):
        relative=f"{row['session_id']}/{row['upload_id']}."+('wav' if row['format']=='WAV' else 'mp3')
        if row['local_path']!=relative or row['s3_key']!='muse/uploads/'+relative:
            raise ValueError('UNSAFE_AUDIO_DELETE')
        pending=AUDIO_UPLOADS/'.pending-delete';pending.mkdir(mode=0o700,exist_ok=True)
        target=pending/(str(row['upload_id'])+'.json')
        with tempfile.NamedTemporaryFile(mode='w',dir=pending,prefix='.delete-',delete=False) as file:
            json.dump({'s3_key':row['s3_key'],'local_path':relative},file)
            file.flush();os.fsync(file.fileno());temporary=Path(file.name)
        temporary.replace(target)
        descriptor=os.open(pending,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(descriptor)
        finally:os.close(descriptor)
        return target

    def cleanup(self,receipt):
        try:value=json.loads(receipt.read_text())
        except FileNotFoundError:return True
        key=value['s3_key'];match=re.fullmatch(r'muse/uploads/([0-9a-f-]{36})/([0-9a-f-]{36})\.(wav|mp3)',key)
        if not match:raise ValueError('UNSAFE_AUDIO_DELETE')
        identity,upload_id=map(uuid.UUID,match.groups()[:2]);extension=match.group(3)
        relative=f'{identity}/{upload_id}.{extension}'
        if key!='muse/uploads/'+relative or value['local_path']!=relative or receipt.name!=str(upload_id)+'.json':
            raise ValueError('UNSAFE_AUDIO_DELETE')
        with connection() as conn:
            if conn.execute('SELECT 1 FROM muse.audio_upload WHERE upload_id=%s',(upload_id,)).fetchone():return False
        path=(AUDIO_UPLOADS/relative).resolve()
        if not path.is_relative_to(AUDIO_UPLOADS/str(identity)):raise ValueError('UNSAFE_AUDIO_DELETE')
        self.store.s3.delete_object(Bucket=self.store.bucket,Key=key)
        path.unlink(missing_ok=True);receipt.unlink(missing_ok=True);return True

    def cleanup_pending(self):
        pending=AUDIO_UPLOADS/'.pending-delete'
        if pending.exists():
            for receipt in pending.glob('*.json'):self.cleanup(receipt)

    def delete(self,identity,upload_id,expected):
        with connection() as conn,conn.transaction():
            session=self.store.locked_session(conn,identity);self.store.revision(session,expected)
            row=conn.execute('SELECT * FROM muse.audio_upload WHERE session_id=%s AND upload_id=%s',
                             (identity,upload_id)).fetchone()
            if row is None:raise AppError('INVALID_AUDIO','Audio nu aparține sesiunii sau a fost șters.',404)
            receipt=self.queue_cleanup(row);self.store.obsolete(conn,identity)
            self.store.exhibitions.invalidate(conn,identity,'audio_id',upload_id)
            conn.execute("UPDATE muse.search_run SET status='CANCELLED',stage='AUDIO_DELETED',result=NULL,error=%s,"
                "finished_at=coalesce(finished_at,now()) WHERE request_id IN "
                "(SELECT request_id FROM muse.search_request WHERE session_id=%s AND config->>'audio_id'=%s)",
                (Jsonb({'code':'AUDIO_DELETED','message':'Audio acestei căutări a fost șters.'}),identity,str(upload_id)))
            conn.execute("UPDATE muse.search_request SET config=(config-'audio_id'-'audio_start'-'audio_end')||%s "
                "WHERE session_id=%s AND config->>'audio_id'=%s",(Jsonb({'audio_deleted':True}),identity,str(upload_id)))
            conn.execute('UPDATE muse.app_session SET revision=revision+1,current_run_id=NULL,'
                'active_audio_id=CASE WHEN active_audio_id=%s THEN NULL ELSE active_audio_id END WHERE session_id=%s',
                (upload_id,identity))
            conn.execute('DELETE FROM muse.audio_upload WHERE session_id=%s AND upload_id=%s',(identity,upload_id))
        try:removed=self.cleanup(receipt)
        except Exception:logging.getLogger('muse').exception('Audio cleanup pending: %s',upload_id);removed=False
        return {'upload_id':str(upload_id),'revision':expected+1,'deleted':True,'cleanup_pending':not removed}

    def expire_session(self,conn,identity):
        rows=conn.execute('SELECT * FROM muse.audio_upload WHERE session_id=%s',(identity,)).fetchall()
        for row in rows:
            # Validate the owned paths before direct TTL cleanup; transaction
            # rollback leaves SQL references available for an idempotent retry.
            relative=f"{identity}/{row['upload_id']}."+('wav' if row['format']=='WAV' else 'mp3')
            if row['local_path']!=relative or row['s3_key']!='muse/uploads/'+relative:raise ValueError('UNSAFE_AUDIO_DELETE')
            path=(AUDIO_UPLOADS/relative).resolve()
            if not path.is_relative_to(AUDIO_UPLOADS/str(identity)):raise ValueError('UNSAFE_AUDIO_DELETE')
            self.store.s3.delete_object(Bucket=self.store.bucket,Key=row['s3_key']);path.unlink(missing_ok=True)
        conn.execute('DELETE FROM muse.audio_upload WHERE session_id=%s',(identity,))

    def compare(self,identity,request):
        with connection() as conn,conn.transaction():
            session=self.store.locked_session(conn,identity);self.store.revision(session,request.revision)
            runs=[]
            for run_id in [request.left_run_id,request.right_run_id]:
                row=conn.execute('SELECT r.*,q.config FROM muse.search_run r JOIN muse.search_request q USING(request_id) '
                    'WHERE r.session_id=%s AND r.run_id=%s',(identity,run_id)).fetchone()
                if not row:raise AppError('RUN_NOT_FOUND','Căutarea aleasă nu aparține sesiunii.',404)
                if row['status'] not in ['SUCCEEDED','STALE'] or not row['result']:
                    raise AppError('INVALID_COMPARISON','Alege două căutări finalizate, cu fișiere încă disponibile.')
                config=row['config']
                if not config.get('upload_id') or not config.get('audio_id') or not config.get('beta',0)>0:
                    raise AppError('INVALID_COMPARISON','Comparația cere aceeași fotografie și câte un sunet activ în ambele căutări.')
                for table,column in [('app_upload','upload_id'),('audio_upload','audio_id')]:
                    if not conn.execute(f'SELECT 1 FROM muse.{table} WHERE session_id=%s AND upload_id=%s',
                                        (identity,config[column])).fetchone():
                        raise AppError('INVALID_COMPARISON','Un fișier folosit în comparație nu mai este disponibil.')
                runs.append(row)
            ignored={'revision','audio_id','audio_start','audio_end'}
            left,right=[{k:v for k,v in r['config'].items() if k not in ignored} for r in runs]
            if left!=right:raise AppError('INVALID_COMPARISON','Păstrează aceeași fotografie, regiune, text, ponderi și filtre; schimbă numai sunetul sau fragmentul.')
            audio_signatures=[tuple(r['result']['audio']['preprocessing'][key] for key in
                                    ['source_sha256','start_frame','end_frame']) for r in runs]
            if audio_signatures[0]==audio_signatures[1]:
                raise AppError('INVALID_COMPARISON','Alege două sunete sau fragmente diferite pentru comparație.')
            for key in ['corpus_sha256','artifact_sha256','profile_id','audio_profile_id']:
                if runs[0]['result'][key]!=runs[1]['result'][key]:raise AppError('INVALID_COMPARISON','Căutările folosesc profiluri sau colecții diferite.')
            if runs[0]['result']['audio']['profile_sha256']!=runs[1]['result']['audio']['profile_sha256']:
                raise AppError('INVALID_COMPARISON','Profilurile audio nu coincid.')
            def side(row):
                result=row['result']
                return {'run_id':str(row['run_id']),'revision':row['revision'],'status':row['status'],
                        'configuration':row['config'],'results':result['results'],
                        'audio_matches':result['audio']['matches'],
                        'audio_interval':result['audio']['preprocessing'],
                        'eligible_count':result['eligible_count']}
            return {'revision':session['revision'],'left':side(runs[0]),'right':side(runs[1]),
                    'same_photo_and_configuration_verified':True,'history_comparison':True,
                    'note':'Comparație a două căutări salvate; nu modifică rezultatul curent. Scorurile nu sunt probabilități.'}
