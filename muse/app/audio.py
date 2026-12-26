"""Bounded audio validation and a lazy, versioned CLAP → text → CLIP channel."""
from collections import OrderedDict
import copy
from datetime import datetime,timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import threading
import time
import uuid
import numpy as np
import soundfile as sf
from muse.encoders import (ROOT,CLIP_SPACE,CLAP_SPACE,ClapEncoder,audio_input,
                           audio_bridge,file_sha)
from muse.app.models import AppError

MAX_AUDIO_BYTES=20*1024*1024
BANK_SHA='dc7676dfd8f118604f0d0e71edfa241c5f911138845205b3cc9aa4fe28156e34'
ENCODER_SHA='93441a5d85b7836f991fac03165f62fc3675360c534c2a93c54b0568a67e7895'


def inspect_audio(raw):
    if not raw or len(raw)>MAX_AUDIO_BYTES:
        raise AppError('INVALID_AUDIO','Fișierul audio trebuie să aibă cel mult 20 MiB.',413 if raw else 422)
    try:
        with sf.SoundFile(io.BytesIO(raw)) as source:
            rate=source.samplerate;frames=len(source);channels=source.channels
            if source.format not in ('WAV','MP3'):
                raise AppError('INVALID_AUDIO','Acceptăm fișiere audio WAV sau MP3 valide.')
            if not 8000<=rate<=192000 or not 1<=channels<=8:
                raise AppError('INVALID_AUDIO','Audio trebuie să aibă 1–8 canale și rata între 8 și 192 kHz.')
            duration=frames/rate
            if not 5<=duration<=30:
                raise AppError('INVALID_AUDIO','Încarcă un audio între 5 și 30 de secunde.')
            read_frames=0
            for block in source.blocks(blocksize=65536,dtype='float32',always_2d=True):
                if not np.isfinite(block).all():raise AppError('INVALID_AUDIO','Audio conține eșantioane nevalide.')
                read_frames+=len(block)
                if read_frames>30*rate:raise AppError('INVALID_AUDIO','Audio depășește 30 de secunde.')
            if read_frames!=frames:raise AppError('INVALID_AUDIO','Fișierul audio este incomplet.')
            return {'format':source.format,'rate':rate,'channels':channels,'frames':frames,
                    'duration_s':duration,'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest(),
                    'extension':'wav' if source.format=='WAV' else 'mp3',
                    'media_type':'audio/wav' if source.format=='WAV' else 'audio/mpeg'}
    except AppError:raise
    except (RuntimeError,OSError,ValueError) as error:
        raise AppError('INVALID_AUDIO','Fișierul nu poate fi decodat ca WAV/MP3 valid.') from error


def segment_frames(row,start,end):
    duration=row['frames']/row['rate'];end=min(duration,10.) if end is None else end
    if not np.isfinite(start) or not np.isfinite(end) or not(0<=start<end<=duration) or not .1-1e-9<=end-start<=10+1e-9:
        raise AppError('INVALID_AUDIO_SEGMENT','Alege un fragment de 0,1–10 secunde în limitele fișierului.')
    first,last=round(start*row['rate']),round(end*row['rate'])
    if not 0<last-first<=10*row['rate']:
        raise AppError('INVALID_AUDIO_SEGMENT','Fragmentul nu are un număr valid de cadre.')
    return first,last,float(end)


def decoder_interval(row,first,last,start=None,end=None):
    """Canonical frame window, preserving M02's decoder and every sample.

    Decimal 0.3-0.2 can be slightly below 0.1 as a float. A one-ULP
    adjustment satisfies the pinned decoder's comparison without moving a
    selected source frame. Effective times and frames remain in its receipt.
    """
    start=first/row['rate'] if start is None else float(start)
    end=last/row['rate'] if end is None else float(end);duration=row['frames']/row['rate']
    for _ in range(8):
        if end-start<.1:
            if end<duration:end=math.nextafter(end,math.inf)
            else:start=math.nextafter(start,-math.inf)
        elif end-start>10:end=math.nextafter(end,-math.inf)
        else:break
    if round(start*row['rate'])!=first or round(end*row['rate'])!=last:
        raise AppError('INVALID_AUDIO_SEGMENT','Limitele fragmentului nu pot fi reprezentate exact în cadre.')
    return start,end


class AudioChannel:
    def __init__(self):
        frozen=json.loads((ROOT/'evaluare/muse/rulari/m02-20261021-01/profiles.json').read_text())
        self.source=frozen['clap']['source_manifest']
        self.profile={'id':'muse-audio-bridge-v1','CLAP_space':CLAP_SPACE,'output_space':CLIP_SPACE,
            'model_source':self.source,'encoder_source_sha256':ENCODER_SHA,'bank_sha256':BANK_SHA,
            'bank_id':'muse-audiovisual-v1','top_n':3,'temperature':.07,'weak_margin':.01,
            'preprocessing':frozen['clap']['prepared_audio'],'silence_rms_threshold':1e-6,
            'source_policy':{'formats':['WAV','MP3'],'max_bytes':MAX_AUDIO_BYTES,
                             'duration_s':[5,30],'rate_hz':[8000,192000],'channels':[1,8]},
            'cache_key':'session/upload/source_sha/start_frame/end_frame/profile_sha/bank_sha',
            'cache_capacity':16}
        self.profile_sha=hashlib.sha256(json.dumps(self.profile,sort_keys=True).encode()).hexdigest()
        self.encoder=None;self.descriptions=None;self.visual=None;self.bank=None
        self.cache=OrderedDict();self.lock=threading.RLock();self.hits=0;self.misses=0;self.inferences=0

    def ensure_loaded(self,clip):
        if self.encoder is not None:return 0.
        tick=time.perf_counter()
        try:
            bank_path=ROOT/'muse/audio_visual_bank.json'
            if file_sha(bank_path)!=BANK_SHA or file_sha(ROOT/'muse/encoders.py')!=ENCODER_SHA:
                raise ValueError('AUDIO_PROFILE_DRIFT')
            directory=Path(os.environ.get('MUSE_MODEL_ROOT','/models'))/'clap'
            if json.loads((directory/'source_manifest.json').read_text())!=self.source:
                raise ValueError('CLAP_SOURCE_MANIFEST_DRIFT')
            for item in self.source['files']:
                if file_sha(directory/item['file'])!=item['sha256']:raise ValueError('CLAP_ASSET_DRIFT')
            bank=json.loads(bank_path.read_text())['entries'];encoder=ClapEncoder()
            descriptions=encoder.texts([r['sound'] for r in bank])
            visual=clip.texts([r['visual'] for r in bank])
            if descriptions.space!=CLAP_SPACE or visual.space!=CLIP_SPACE:
                raise ValueError('INCOMPATIBLE_BRIDGE_SPACES')
            self.bank=bank;self.descriptions=descriptions;self.visual=visual;self.encoder=encoder
        except Exception as error:
            raise AppError('MODEL_UNAVAILABLE','Modelul audio nu este disponibil. Reîncearcă sau dezactivează explicit sunetul.',503) from error
        return (time.perf_counter()-tick)*1000

    def analyze(self,row,path,start,end,clip,store,progress):
        tick=time.perf_counter();first,last,end=segment_frames(row,start,end)
        key=(str(row['session_id']),str(row['upload_id']),row['sha256'],first,last,self.profile_sha,BANK_SHA)
        with self.lock:
            value=self.cache.get(key)
            if value and value['expires_at']>datetime.now(timezone.utc):
                self.hits+=1;self.cache.move_to_end(key)
                result=copy.deepcopy(value['result']);result['cache_hit']=True
                return value['query'],result,{'audio_total_ms':(time.perf_counter()-tick)*1000,
                    'audio_decode_ms':0.,'audio_inference_ms':0.,'audio_model_load_ms':0.}
            self.cache.pop(key,None);self.misses+=1
        progress('AUDIO_PREPARING');decode=time.perf_counter()
        decode_start,decode_end=decoder_interval(row,first,last,start,end)
        try:wave,preprocessing=audio_input(path,decode_start,decode_end)
        except ValueError as error:
            code='UNINFORMATIVE_AUDIO' if str(error)=='UNINFORMATIVE_AUDIO_SILENCE' else 'AUDIO_FAILED'
            message='Fragmentul este tăcut sau prea slab pentru analiză. Alege alt fragment.' if code=='UNINFORMATIVE_AUDIO' else 'Fragmentul audio nu poate fi procesat. Alege alt fișier sau dezactivează explicit sunetul.'
            raise AppError(code,message) from error
        decode_ms=(time.perf_counter()-decode)*1000
        progress('AUDIO_MODEL_LOADING');load_ms=self.ensure_loaded(clip)
        progress('AUDIO_ENCODING');infer=time.perf_counter()
        try:
            vector=self.encoder.audio(wave);self.inferences+=1
            query,trace=audio_bridge(vector,self.descriptions,self.visual,self.bank,top_n=3,temperature=.07)
        except Exception as error:
            raise AppError('AUDIO_FAILED','Analiza audio a eșuat. Reîncearcă sau dezactivează explicit sunetul.') from error
        inference_ms=(time.perf_counter()-infer)*1000
        for match in trace['matches']:
            match['association']=next(r['association'] for r in self.bank if r['id']==match['id'])
        detail={**trace,'preprocessing':preprocessing,'profile_id':self.profile['id'],
            'profile_sha256':self.profile_sha,'profile':self.profile,'bank_sha256':BANK_SHA,
            'analysis_id':str(uuid.uuid4()),'cache_hit':False,'clap_vector':vector.values[0].tolist(),
            'association_status':'Curatorial hypotheses, not objective emotions or human judgments'}
        def remember():
            with self.lock:
                self.cache[key]={'query':query,'result':copy.deepcopy(detail),'expires_at':row['expires_at']}
                self.cache.move_to_end(key)
                while len(self.cache)>16:self.cache.popitem(last=False)
        store.audio.cache_if_live(row['session_id'],row['upload_id'],remember)
        return query,detail,{'audio_total_ms':(time.perf_counter()-tick)*1000,
            'audio_decode_ms':decode_ms,'audio_inference_ms':inference_ms,'audio_model_load_ms':load_ms}

    def forget(self,session_id,upload_id=None):
        with self.lock:
            for key in list(self.cache):
                if key[0]==str(session_id) and (upload_id is None or key[1]==str(upload_id)):
                    del self.cache[key]

    def prune(self,store):
        with self.lock:
            if not self.cache:return
        live=store.audio.live_uploads();now=datetime.now(timezone.utc)
        with self.lock:
            for key in list(self.cache):
                if key[:2] not in live or self.cache[key]['expires_at']<=now:del self.cache[key]

    def status(self):
        with self.lock:return {'loaded':self.encoder is not None,'cache_entries':len(self.cache),
            'hits':self.hits,'misses':self.misses,'inferences':self.inferences,'profile_id':self.profile['id']}
