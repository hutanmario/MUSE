"""One durable PostgreSQL-backed ML worker; process restart retries pending jobs."""
import logging
import threading
import time
from muse.app.models import AppError,Search

log=logging.getLogger('muse.worker')


class Worker:
    def __init__(self,store,engine):
        self.store=store;self.engine=engine;self.stop=threading.Event()
        self.thread=threading.Thread(target=self.loop,name='muse-single-ml',daemon=True)

    def loop(self):
        housekeeping=0
        while not self.stop.is_set():
            try:
                if time.monotonic()>housekeeping:
                    try:self.store.expire()
                    finally:self.engine.audio.prune(self.store)
                    housekeeping=time.monotonic()+60
                job=self.store.next_job()
                if not job:self.stop.wait(.1);continue
                if not self.store.current(job):self.store.finish(job);continue
                try:
                    request=Search.model_validate(job['config']);path=None
                    if request.upload_id:
                        path=self.store.upload_path(self.store.upload(job['session_id'],request.upload_id))
                    audio_upload=None
                    if request.beta>0:
                        audio=self.store.audio.upload(job['session_id'],request.audio_id)
                        audio_upload=(audio,self.store.audio.path(audio))
                    result=self.engine.search(request,path,self.store,lambda stage:self.store.stage(job['run_id'],stage),audio_upload=audio_upload)
                    self.store.finish(job,result=result)
                except AppError as error:self.store.finish(job,error={'code':error.code,'message':error.message})
                except ValueError as error:
                    code='INVALID_REGION' if str(error)=='INVALID_REGION' else 'MODEL_UNAVAILABLE'
                    self.store.finish(job,error={'code':code,'message':'Procesarea nu a putut fi finalizată. Verifică intrarea și reîncearcă.'})
                    log.exception('Search failed: %s',job['run_id'])
                except Exception:
                    log.exception('Worker failure: %s',job['run_id'])
                    self.store.finish(job,error={'code':'MODEL_UNAVAILABLE','message':'Procesarea nu este disponibilă. Reîncearcă explicit.'})
            except Exception:
                log.exception('Worker dispatch unavailable');self.stop.wait(1)

    def start(self):self.thread.start()
    def close(self):self.stop.set();self.thread.join(timeout=30)
