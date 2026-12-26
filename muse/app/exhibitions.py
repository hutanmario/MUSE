"""Durable server-owned exhibitions, exact eligible domain and MMR selection."""
import uuid
import numpy as np
from pydantic import Field,StrictInt
from typing import Literal
from psycopg.types.json import Jsonb
from muse.encoders import ROOT,CLIP_SPACE,Vectors,image_scores,cosine,file_sha
from muse.app.models import InputModel,AppError,Filters,eligible
from muse.app.store import connection
from muse.app.engine import rrf

PROFILE={'id':'muse-exhibition-mmr-v1',
 'formula':'coherence*relevance - (1-coherence)*max_CLIP_similarity - 0.08*(1-coherence)*known_artist_repeat',
 'similarity':'(1+cosine(art_CLIP,selected_art_CLIP))/2; zero redundancy for empty selection',
 'relevance':'source combined score; metadata s/(1+s); RRF s/(2/61), zero outside top50 union',
 'domain':'all server-filtered artworks; metadata mode additionally requires lexical match',
 'tie_break':'artwork_id ascending','pins':'preselected; original slots preserved during diversification',
 'replacement':'exclude all selected IDs, including replaced ID; preserve every other slot',
 'artist_penalty':.08}


class ExhibitionCreate(InputModel):
    revision:StrictInt=Field(ge=0)
    expected_version:StrictInt|None=Field(default=None,ge=1)
    run_id:uuid.UUID
    title:str=Field(default='Perspective personale',min_length=1,max_length=100)
    target_count:StrictInt=Field(default=6,ge=6,le=8)
    coherence:float=Field(default=.75,ge=0,le=1)
    artwork_ids:list[str]=Field(default_factory=list,max_length=8)


class ExhibitionEdit(InputModel):
    revision:StrictInt=Field(ge=0)
    version:StrictInt=Field(ge=1)
    action:Literal['title','reorder','pin','replace','diversify']
    title:str|None=Field(default=None,min_length=1,max_length=100)
    artwork_ids:list[str]|None=Field(default=None,max_length=8)
    artwork_id:str|None=Field(default=None,max_length=100)
    replacement_id:str|None=Field(default=None,max_length=100)
    pinned:bool|None=None
    coherence:float|None=Field(default=None,ge=0,le=1)


def artwork(engine,identity):
    i=engine.positions.get(identity)
    if i is None:raise AppError('ARTWORK_NOT_FOUND','Opera nu există în colecție.',404)
    r=engine.records[i]
    return {'artwork_id':identity,'title':r['title'],'artist':r['artist_display'],
        **{k:r[k] for k in ['date_display','date_start','date_end','type','technique','credit_line','license','source_url']},
        'image_url':f'/api/artworks/{identity}/image','media_sha256':r['media']['sha256']}


def art_path(engine,identity):
    r=engine.records[engine.positions[identity]];p=(ROOT/r['media']['local_path']).resolve()
    if not p.is_relative_to((ROOT/'date/muse/media/cma').resolve()) or not p.is_file() or file_sha(p)!=r['media']['sha256']:
        raise AppError('INVALID_MEDIA','Imaginea operei nu poate fi verificată.',503)
    return p


def select(engine,domain,relevance,count,coherence,fixed=(),excluded=()):
    """Deterministic greedy MMR over the complete eligible domain, no inference."""
    selected=list(fixed);pool=set(domain)-set(selected)-set(excluded);added=[]
    while pool and len(added)<count:
        def value(identity):
            i=engine.positions[identity]
            redundancy=max(((1+float(np.clip(engine.C[i]@engine.C[engine.positions[s]],-1,1)))/2 for s in selected),default=0.)
            artist=engine.records[i]['artist_display']
            repeated=bool(artist and any(engine.records[engine.positions[s]]['artist_display']==artist for s in selected))
            return coherence*relevance[identity]-(1-coherence)*redundancy-.08*(1-coherence)*repeated
        best=min(pool,key=lambda identity:(-value(identity),identity))
        selected.append(best);added.append(best);pool.remove(best)
    return added


class Exhibitions:
    def __init__(self,store):self.store=store;self.engine=None

    def migrate(self,conn,engine):
        conn.execute((ROOT/'muse/app/schema_exhibition.sql').read_text());self.engine=engine

    @staticmethod
    def invalidate(conn,identity,column=None,upload_id=None):
        if column:
            if column not in ['upload_id','audio_id']:raise ValueError('INVALID_MEDIA_COLUMN')
            conn.execute(f"DELETE FROM muse.exhibition e USING muse.search_request q,muse.search_run r "
                f"WHERE e.session_id=%s AND e.source_run_id=r.run_id AND r.request_id=q.request_id AND q.config->>%s=%s",
                (identity,column,str(upload_id)))
        else:conn.execute('DELETE FROM muse.exhibition WHERE session_id=%s',(identity,))

    def source(self,conn,identity,run_id):
        r=conn.execute('SELECT r.*,q.config FROM muse.search_run r JOIN muse.search_request q USING(request_id) '
                       'WHERE r.session_id=%s AND r.run_id=%s',(identity,run_id)).fetchone()
        if not r:raise AppError('RUN_NOT_FOUND','Căutarea nu aparține sesiunii.',404)
        if r['status'] not in ['SUCCEEDED','STALE'] or not r['result']:
            raise AppError('INVALID_EXHIBITION','Alege o căutare finalizată, cu intrările încă disponibile.')
        result=r['result']
        if result['artifact_sha256']!=self.engine.receipt['artifact_sha256'] or result['profile_id']!=self.engine.receipt['profile']['id']:
            raise AppError('INVALID_EXHIBITION','Profilul căutării nu coincide cu indexul disponibil.')
        for table,key in [('app_upload','upload_id'),('audio_upload','audio_id')]:
            if r['config'].get(key) and not conn.execute(f'SELECT 1 FROM muse.{table} WHERE session_id=%s AND upload_id=%s',
                    (identity,r['config'][key])).fetchone():
                raise AppError('MEDIA_DELETED','O intrare a expoziției a fost ștearsă.',410)
        return r

    def ranking(self,run):
        result=run['result'];c=run['config'];indices,_=eligible(self.engine.records,Filters.model_validate(c['filters']))
        identities=[self.engine.records[i]['artwork_id'] for i in indices]
        q=result['query_vectors'];scores={};base=None
        if c['mode']!='metadata':
            if q['clip'] is not None:
                query=Vectors(CLIP_SPACE,np.asarray([q['clip']],dtype=np.float32))
                vectors=Vectors(CLIP_SPACE,self.engine.C[indices])
                if q['hsv'] is not None:
                    _,_,base=image_scores(query,vectors,np.asarray(q['hsv'],dtype=np.float32),self.engine.H[indices],c['alpha'])
                else:base=(1+cosine(query,vectors)[0])/2
            if c['beta']>0:
                audio=(1+cosine(Vectors(CLIP_SPACE,np.asarray([q['audio_clip']],dtype=np.float32)),Vectors(CLIP_SPACE,self.engine.C[indices]))[0])/2
                base=audio if base is None else (1-c['beta'])*base+c['beta']*audio
            scores=dict(zip(identities,map(float,base)))
        metadata=self.store.metadata_search(c['text'],identities) if c['mode'] in ['metadata','rrf'] else []
        if c['mode']=='metadata':
            scores=dict(metadata);identities=[i for i,_ in metadata];relevance={i:s/(1+s) for i,s in scores.items()}
        elif c['mode']=='rrf':
            ordered=sorted(identities,key=lambda i:(-scores[i],i))
            fusion=dict(rrf([ordered[:50],[i for i,_ in metadata[:50]]]))
            scores={i:float(fusion.get(i,0)) for i in identities};relevance={i:s/(2/61) for i,s in scores.items()}
        else:relevance=scores
        if not identities:raise AppError('NO_ELIGIBLE_ARTWORKS','Nicio operă nu respectă această căutare.')
        return identities,scores,relevance

    def row(self,conn,identity):
        r=conn.execute('SELECT * FROM muse.exhibition WHERE session_id=%s FOR UPDATE',(identity,)).fetchone()
        if not r:raise AppError('EXHIBITION_NOT_FOUND','Nu există încă o expoziție salvată.',404)
        return r

    def view(self,row,run,domain,scores):
        items=[{**artwork(self.engine,item['artwork_id']),'position':i+1,'pinned':item['pinned'],
                'score':scores[item['artwork_id']]} for i,item in enumerate(row['items'])]
        c=run['config'];photo=c.get('upload_id');audio=c.get('audio_id') if c.get('beta',0)>0 else None
        return {'exhibition_id':str(row['exhibition_id']),'version':row['version'],'title':row['title'],
            'target_count':row['target_count'],'coherence':row['coherence'],'items':items,
            'eligible_count':len(domain),'alternative_count':len(set(domain)-{x['artwork_id'] for x in items}),
            'insufficient':len(items)<row['target_count'],'source_run_id':str(run['run_id']),
            'source_revision':run['revision'],'configuration':c,'corpus_id':run['result']['corpus_id'],
            'profile':PROFILE,'updated_at':row['updated_at'],
            'photo_url':f'/api/sessions/{row["session_id"]}/runs/{run["run_id"]}/comparison/image' if photo else None,
            'audio_url':f'/api/sessions/{row["session_id"]}/audio/{audio}/file' if audio else None}

    def get(self,identity):
        with connection() as conn,conn.transaction():
            self.store.locked_session(conn,identity);row=self.row(conn,identity)
            run=self.source(conn,identity,row['source_run_id']);domain,scores,_=self.ranking(run)
            return self.view(row,run,domain,scores)

    def create(self,identity,p):
        with connection() as conn,conn.transaction():
            session=self.store.locked_session(conn,identity);self.store.revision(session,p.revision)
            old=conn.execute('SELECT * FROM muse.exhibition WHERE session_id=%s FOR UPDATE',(identity,)).fetchone()
            if (old and p.expected_version!=old['version']) or (not old and p.expected_version is not None):
                raise AppError('STALE_EXHIBITION','Expoziția a fost modificată. Reîncarcă selecția.',409)
            run=self.source(conn,identity,p.run_id)
            if run['run_id']!=session['current_run_id'] or run['revision']!=session['revision']:
                raise AppError('STALE_REVISION','Construiește expoziția din căutarea curentă.',409)
            domain,scores,relevance=self.ranking(run)
            if len(set(p.artwork_ids))!=len(p.artwork_ids) or any(i not in domain for i in p.artwork_ids):
                raise AppError('INVALID_EXHIBITION','Selecția conține duplicate sau opere care nu respectă filtrele.')
            if p.artwork_ids and len(p.artwork_ids)!=p.target_count:
                raise AppError('INVALID_EXHIBITION','Selecția manuală trebuie să aibă numărul de lucrări cerut.')
            ids=p.artwork_ids or select(self.engine,domain,relevance,p.target_count,p.coherence)
            title=p.title.strip()
            if not title:raise AppError('INVALID_EXHIBITION','Dă un nume expoziției.')
            row=conn.execute('INSERT INTO muse.exhibition(session_id,exhibition_id,source_run_id,version,title,target_count,coherence,items,profile_id) '
                'VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(session_id) DO UPDATE SET exhibition_id=excluded.exhibition_id,'
                'source_run_id=excluded.source_run_id,version=excluded.version,title=excluded.title,target_count=excluded.target_count,'
                'coherence=excluded.coherence,items=excluded.items,profile_id=excluded.profile_id,updated_at=now() RETURNING *',
                (identity,uuid.uuid4(),p.run_id,old['version']+1 if old else 1,title,p.target_count,p.coherence,
                 Jsonb([{'artwork_id':i,'pinned':False} for i in ids]),PROFILE['id'])).fetchone()
            return self.view(row,run,domain,scores)

    def edit(self,identity,p):
        with connection() as conn,conn.transaction():
            session=self.store.locked_session(conn,identity);self.store.revision(session,p.revision)
            row=self.row(conn,identity)
            if row['version']!=p.version:raise AppError('STALE_EXHIBITION','Expoziția a fost modificată. Reîncarcă selecția.',409)
            run=self.source(conn,identity,row['source_run_id']);domain,scores,relevance=self.ranking(run)
            items=row['items'];ids=[i['artwork_id'] for i in items];fixed=[i['artwork_id'] for i in items if i['pinned']]
            if p.action=='title':
                if not p.title or not p.title.strip():raise AppError('INVALID_EXHIBITION','Dă un nume expoziției.')
                row['title']=p.title.strip()
            elif p.action=='reorder':
                if p.artwork_ids is None or len(p.artwork_ids)!=len(ids) or set(p.artwork_ids)!=set(ids):
                    raise AppError('INVALID_EXHIBITION','Reordonarea trebuie să păstreze exact aceleași opere.')
                items=[next(i for i in items if i['artwork_id']==a) for a in p.artwork_ids]
            elif p.action in ['pin','replace']:
                if p.artwork_id not in ids:raise AppError('INVALID_EXHIBITION','Opera nu este în expoziție.')
                index=ids.index(p.artwork_id)
                if p.action=='pin':
                    if p.pinned is None:raise AppError('INVALID_EXHIBITION','Specifică starea fixării.')
                    items[index]['pinned']=p.pinned
                else:
                    if p.artwork_id in fixed:raise AppError('PINNED_ARTWORK','Deblochează opera înainte de înlocuire.',409)
                    candidates=set(domain)-set(ids)
                    if not candidates:raise AppError('NO_ALTERNATIVE','Nicio altă operă nu respectă filtrele acestei căutări.')
                    if p.replacement_id and p.replacement_id not in candidates:
                        raise AppError('INVALID_EXHIBITION','Alternativa nu respectă filtrele sau este deja selectată.')
                    replacement=p.replacement_id or select(self.engine,domain,relevance,1,row['coherence'],fixed=[i for i in ids if i!=p.artwork_id],excluded=[p.artwork_id])[0]
                    items[index]={'artwork_id':replacement,'pinned':False}
            else:
                if p.coherence is None:raise AppError('INVALID_EXHIBITION','Specifică direcția selecției.')
                row['coherence']=p.coherence
                choices=iter(select(self.engine,domain,relevance,row['target_count']-len(fixed),p.coherence,fixed=fixed))
                slots=max(len(items),min(row['target_count'],len(domain)))
                items=[items[i] if i<len(items) and items[i]['pinned'] else {'artwork_id':a,'pinned':False}
                       for i in range(slots) if (i<len(items) and items[i]['pinned']) or (a:=next(choices,None)) is not None]
            row=conn.execute('UPDATE muse.exhibition SET version=version+1,title=%s,coherence=%s,items=%s,updated_at=now() '
                'WHERE session_id=%s RETURNING *',(row['title'],row['coherence'],Jsonb(items),identity)).fetchone()
            return self.view(row,run,domain,scores)
