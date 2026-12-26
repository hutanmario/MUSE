"""Local MUSE API, HTML interface and durable exact-search worker."""
from contextlib import asynccontextmanager
from datetime import datetime,timezone
import json
import logging
from pathlib import Path
import time
from uuid import UUID
from fastapi import FastAPI,File,Form,Request,UploadFile
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse,HTMLResponse,JSONResponse,Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from muse.encoders import ROOT,file_sha
from muse.app.models import AppError,CompareAudio,DeleteUpload,Search,RO_VOCABULARY
from muse.app.media import prepare,MAX_BYTES
from muse.app.engine import Engine
from muse.app.store import Store
from muse.app.worker import Worker
from muse.app.audio import MAX_AUDIO_BYTES,inspect_audio
from muse.app.exhibitions import ExhibitionCreate,ExhibitionEdit,artwork,art_path
from muse.app.presentation import artwork_palette,comparison,export_data,poster
from muse.app.store import connection

STATIC=Path(__file__).parent/'static'


class BodyLimit:
    def __init__(self,app):self.app=app
    async def __call__(self,scope,receive,send):
        if scope['type']!='http':return await self.app(scope,receive,send)
        is_audio=scope['path'].endswith('/audio')
        is_upload=scope['path'].endswith('/uploads') or is_audio
        media_code='INVALID_AUDIO' if is_audio else 'INVALID_MEDIA'
        limit=(MAX_AUDIO_BYTES if is_audio else MAX_BYTES)+65536 if is_upload else 65536
        headers=dict(scope['headers'])
        if headers.get(b'content-length',b'0').isdigit() and int(headers.get(b'content-length',b'0'))>limit:
            response=JSONResponse({'error':{'code':media_code if is_upload else 'INVALID_REQUEST','message':'Cererea depășește limita permisă.'}},status_code=413)
            return await response(scope,receive,send)
        count=0
        async def bounded():
            nonlocal count
            message=await receive();count+=len(message.get('body',b''))
            if count>limit:raise AppError(media_code if is_upload else 'INVALID_REQUEST','Cererea depășește limita permisă.',413)
            return message
        await self.app(scope,bounded,send)


@asynccontextmanager
async def lifespan(app):
    start=time.perf_counter();store=Store();engine=Engine();store.migrate(engine)
    leader=store.leader();store.recover();worker=Worker(store,engine)
    app.state.store=store;app.state.engine=engine;app.state.worker=worker
    app.state.startup_s=time.perf_counter()-start;worker.start()
    logging.getLogger('muse').info('MUSE ready: 1500 artworks, startup %.2fs',app.state.startup_s)
    try:yield
    finally:worker.close();leader.close()


app=FastAPI(title='MUSE',version='m06-v1',lifespan=lifespan,docs_url=None,redoc_url=None)
app.add_middleware(BodyLimit)
app.mount('/static',StaticFiles(directory=STATIC),name='static')


@app.exception_handler(AppError)
async def app_error(request,error):
    return JSONResponse({'error':{'code':error.code,'message':error.message}},status_code=error.status)


@app.exception_handler(RequestValidationError)
async def validation_error(request,error):
    messages=' '.join(str(e.get('msg','')) for e in error.errors())
    code=next((c for c in ['INPUT_REQUIRED','INVALID_REGION','INVALID_WEIGHTS'] if c in messages),'INVALID_REQUEST')
    return JSONResponse({'error':{'code':code,'message':messages or 'Datele cererii nu sunt valide.'}},status_code=422)


@app.exception_handler(StarletteHTTPException)
async def protocol_error(request,error):
    # FastAPI wraps multipart receive errors in HTTP400. Preserve the source
    # limit error so chunked requests receive the same explicit HTTP413.
    cause=error
    while cause is not None:
        if isinstance(cause,AppError):return await app_error(request,cause)
        cause=cause.__cause__
    return JSONResponse({'error':{'code':'INVALID_REQUEST','message':'Cererea nu poate fi procesată.'}},status_code=error.status_code)


@app.middleware('http')
async def response_headers(request,call_next):
    response=await call_next(request)
    response.headers['X-Content-Type-Options']='nosniff'
    response.headers['Referrer-Policy']='same-origin'
    response.headers['Cache-Control']='no-store'
    response.headers['Content-Security-Policy']="default-src 'self'; img-src 'self' blob: data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'"
    return response


@app.get('/',response_class=HTMLResponse)
def home():return HTMLResponse((STATIC/'index.html').read_text())


@app.get('/api/health')
def health():
    import resource
    import psutil
    engine=app.state.engine
    return {'status':'ready','artworks':len(engine.records),'profile_id':engine.receipt['profile']['id'],
            'artifact_sha256':engine.receipt['artifact_sha256'],'startup_s':app.state.startup_s,
            'audio':engine.audio.status(),
            'process_memory':{'rss_bytes':psutil.Process().memory_info().rss,
                              'peak_rss_kib':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                              'scope':'API PID lifetime; Linux ru_maxrss is KiB'}}


@app.get('/api/catalog')
def catalog():
    records=app.state.engine.records
    return {'corpus_id':'cma-20261021-v1','count':len(records),
        'types':sorted({r['type'] for r in records}),
        'artists':sorted({r['artist_display'] for r in records if r['artist_display']}),
        'unknown_artists':sum(not r['artist_display'] for r in records),
        'unknown_dates':sum(r['date_start'] is None or r['date_end'] is None for r in records),
        'romanian_vocabulary':RO_VOCABULARY,'text_support':'English model input; Romanian only through displayed confirmed vocabulary',
        'alpha_initial':.5,'alpha_final_selected':None,
        'featured':[artwork(app.state.engine,records[i]['artwork_id']) for i in [128,168,118]]}


@app.post('/api/sessions',status_code=201)
def create_session():return app.state.store.create_session()


@app.get('/api/sessions/{session_id}')
def session(session_id:UUID):return app.state.store.session(session_id)


@app.delete('/api/sessions/{session_id}')
def delete_session(session_id:UUID,payload:DeleteUpload):
    result=app.state.store.delete_session(session_id,payload.revision)
    app.state.engine.audio.forget(session_id)
    return result


@app.post('/api/sessions/{session_id}/uploads',status_code=201)
async def upload(session_id:UUID,file:UploadFile=File(...),revision:int=Form(...)):
    from starlette.concurrency import run_in_threadpool
    try:
        data=await file.read(MAX_BYTES+1)
        if len(data)>MAX_BYTES:raise AppError('INVALID_MEDIA','Fotografia depășește limita de 10 MiB.',413)
        clean,meta=await run_in_threadpool(prepare,data)
        return await run_in_threadpool(app.state.store.add_upload,session_id,revision,clean,
            meta['source_sha256'],meta['source_bytes'],meta['width'],meta['height'])
    finally:await file.close()


@app.get('/api/sessions/{session_id}/uploads/{upload_id}/image')
def upload_image(session_id:UUID,upload_id:UUID):
    row=app.state.store.upload(session_id,upload_id)
    return FileResponse(app.state.store.upload_path(row),media_type='image/png')


@app.delete('/api/sessions/{session_id}/uploads/{upload_id}')
def delete_upload(session_id:UUID,upload_id:UUID,payload:DeleteUpload):
    return app.state.store.delete_upload(session_id,upload_id,payload.revision)


@app.post('/api/sessions/{session_id}/audio',status_code=201)
async def audio_upload(session_id:UUID,file:UploadFile=File(...),revision:int=Form(...)):
    from starlette.concurrency import run_in_threadpool
    try:
        data=await file.read(MAX_AUDIO_BYTES+1)
        if len(data)>MAX_AUDIO_BYTES:raise AppError('INVALID_AUDIO','Audio depășește limita de 20 MiB.',413)
        meta=await run_in_threadpool(inspect_audio,data)
        return await run_in_threadpool(app.state.store.audio.add,session_id,revision,data,meta)
    finally:await file.close()


@app.get('/api/sessions/{session_id}/audio/{upload_id}/file')
def audio_file(session_id:UUID,upload_id:UUID):
    row=app.state.store.audio.upload(session_id,upload_id)
    return FileResponse(app.state.store.audio.path(row),media_type=row['media_type'])


@app.delete('/api/sessions/{session_id}/audio/{upload_id}')
def delete_audio(session_id:UUID,upload_id:UUID,payload:DeleteUpload):
    result=app.state.store.audio.delete(session_id,upload_id,payload.revision)
    app.state.engine.audio.forget(session_id,upload_id)
    return result


@app.post('/api/sessions/{session_id}/audio-comparisons')
def audio_comparison(session_id:UUID,payload:CompareAudio):
    return app.state.store.audio.compare(session_id,payload)


@app.post('/api/sessions/{session_id}/searches',status_code=202)
def search(session_id:UUID,payload:Search):
    app.state.engine.validate_text(payload)
    known={r['type'] for r in app.state.engine.records}
    if payload.filters.artwork_type and payload.filters.artwork_type not in known:
        raise AppError('INVALID_FILTER','Tipul de operă nu există în colecție.')
    return app.state.store.enqueue(session_id,payload,app.state.engine.receipt)


@app.get('/api/sessions/{session_id}/runs/{run_id}')
def run(session_id:UUID,run_id:UUID):return app.state.store.run(session_id,run_id)


@app.get('/api/artworks/{artwork_id}/image')
def artwork_image(artwork_id:str):
    engine=app.state.engine;i=engine.positions.get(artwork_id)
    if i is None:raise AppError('ARTWORK_NOT_FOUND','Opera nu există în colecție.',404)
    record=engine.records[i];path=(ROOT/record['media']['local_path']).resolve()
    if not path.is_relative_to((ROOT/'date/muse/media/cma').resolve()) or file_sha(path)!=record['media']['sha256']:
        raise AppError('INVALID_MEDIA','Imaginea operei nu poate fi verificată.',503)
    return FileResponse(path,media_type='image/jpeg')


@app.get('/api/artworks/{artwork_id}')
def artwork_detail(artwork_id:str):
    engine=app.state.engine;item=artwork(engine,artwork_id)
    item['palette']=artwork_palette(str(art_path(engine,artwork_id)),item['media_sha256'])
    return item


@app.get('/api/sessions/{session_id}/runs/{run_id}/comparison')
def photo_comparison(session_id:UUID,run_id:UUID):return comparison(app.state.store,session_id,run_id)[0]


@app.get('/api/sessions/{session_id}/runs/{run_id}/comparison/image')
def comparison_image(session_id:UUID,run_id:UUID):return Response(comparison(app.state.store,session_id,run_id)[1],media_type='image/png')


@app.get('/api/sessions/{session_id}/exhibition')
def exhibition(session_id:UUID):
    try:return app.state.store.exhibitions.get(session_id)
    except AppError as error:
        if error.code=='EXHIBITION_NOT_FOUND':return None
        raise


@app.post('/api/sessions/{session_id}/exhibition',status_code=201)
def create_exhibition(session_id:UUID,payload:ExhibitionCreate):return app.state.store.exhibitions.create(session_id,payload)


@app.patch('/api/sessions/{session_id}/exhibition')
def edit_exhibition(session_id:UUID,payload:ExhibitionEdit):return app.state.store.exhibitions.edit(session_id,payload)


@app.get('/api/sessions/{session_id}/exhibition/export/{format}')
def export_exhibition(session_id:UUID,format:str,version:int,include_photo:bool=False):
    if format not in ['json','png']:raise AppError('INVALID_REQUEST','Alege export JSON sau PNG.')
    store=app.state.store
    with connection() as conn,conn.transaction():
        store.locked_session(conn,session_id);row=store.exhibitions.row(conn,session_id)
        if version!=row['version']:raise AppError('STALE_EXHIBITION','Expoziția s-a modificat. Reîncarcă înainte de export.',409)
        run=store.exhibitions.source(conn,session_id,row['source_run_id'])
        domain,scores,_=store.exhibitions.ranking(run)
        data=export_data(row,run,store.exhibitions.view(row,run,domain,scores),app.state.engine.receipt)
        if format=='json':
            if include_photo:raise AppError('INVALID_REQUEST','JSON-ul nu include fișiere personale.')
            content=json.dumps(data,ensure_ascii=False,indent=2).encode();media='application/json'
        else:
            photo=None
            if include_photo:
                upload_id=run['config'].get('upload_id')
                if not upload_id:raise AppError('INVALID_MEDIA','Expoziția nu folosește o fotografie personală.')
                upload=conn.execute('SELECT * FROM muse.app_upload WHERE session_id=%s AND upload_id=%s',(session_id,upload_id)).fetchone()
                if not upload:raise AppError('MEDIA_DELETED','Fotografia nu mai este disponibilă.',410)
                from muse.app.media import read_upload
                photo=read_upload(store.upload_path(upload),run['config'].get('region'))
            content=poster(app.state.engine,data,photo);media='image/png'
        return Response(content,media_type=media,headers={'Content-Disposition':f'attachment; filename="muse-exhibition.{format}"'})
