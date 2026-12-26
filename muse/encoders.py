"""Pinned CPU encoders and explicit CLAP-text→CLIP-text bridge for MUSE."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import hashlib
import importlib.util
import io
import json
import math
import os
from pathlib import Path

import numpy as np
from PIL import Image,ImageOps

ROOT=Path(__file__).resolve().parents[1]
CLIP_REV='1a25a446712ba5ee05982a381eed697ef9b435cf'
CLAP_REV='8fa0f1c6d0433df6e97c127f64b2a1d6c0dcda8a'
CLIP_SPACE=f'openclip:ViT-B-32:laion2b_s34b_b79k:{CLIP_REV}'
CLAP_SPACE=f'clap:htsat-unfused:{CLAP_REV}'


def runtime_environment():
    cache=Path('/tmp/muse-transformers')
    cache.mkdir(parents=True,exist_ok=True)
    (cache/'version.txt').write_text('1')
    os.environ['TRANSFORMERS_CACHE']=str(cache)


def file_sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as f:
        while block:=f.read(1024*1024):h.update(block)
    return h.hexdigest()


def unit(values):
    values=np.asarray(values,dtype=np.float32)
    if values.ndim==1:values=values[None,:]
    if values.ndim!=2 or not np.isfinite(values).all():raise ValueError('INVALID_VECTOR')
    norms=np.linalg.norm(values,axis=1,keepdims=True)
    if np.any(norms<1e-8):raise ValueError('ZERO_VECTOR')
    return values/norms


@dataclass(frozen=True)
class Vectors:
    space:str
    values:np.ndarray

    def __post_init__(self):
        if self.values.ndim!=2 or self.values.shape[1]!=512 or not np.isfinite(self.values).all():raise ValueError('INVALID_VECTOR')
        if not np.allclose(np.linalg.norm(self.values,axis=1),1,atol=1e-4):raise ValueError('VECTOR_NOT_NORMALISED')


def cosine(a:Vectors,b:Vectors):
    if a.space!=b.space:raise ValueError('INCOMPATIBLE_EMBEDDING_SPACES')
    return np.clip(a.values@b.values.T,-1,1)


def image_input(path,crop=None):
    raw=Path(path).read_bytes()
    if len(raw)>10*1024*1024:raise ValueError('INVALID_MEDIA_SIZE')
    with Image.open(io.BytesIO(raw)) as source:
        if source.format not in ('JPEG','PNG') or source.width*source.height>24_000_000:raise ValueError('INVALID_MEDIA')
        source.load();image=ImageOps.exif_transpose(source)
        if image.mode in ('RGBA','LA') or 'transparency' in image.info:
            rgba=image.convert('RGBA');background=Image.new('RGBA',rgba.size,'white');image=Image.alpha_composite(background,rgba)
        image=image.convert('RGB')
    if crop is not None:
        if len(crop)!=4 or any(type(v) is not int for v in crop):raise ValueError('INVALID_REGION')
        x1,y1,x2,y2=crop
        if not(0<=x1<x2<=image.width and 0<=y1<y2<=image.height):raise ValueError('INVALID_REGION')
        image=image.crop(tuple(crop))
    return image


@lru_cache(maxsize=1)
def classical():
    path=ROOT/'L3-descriptori/scripts/l3_descriptori.py'
    spec=importlib.util.spec_from_file_location('muse_l3_reused',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def hsv(image):
    value=classical().histograma_hsv(image)
    if value.shape!=(128,) or not np.isfinite(value).all() or np.any(value<0) or not np.isclose(value.sum(),1,atol=1e-6):raise ValueError('INVALID_HSV')
    return value


class ClipEncoder:
    space=CLIP_SPACE

    def __init__(self):
        runtime_environment()
        from comun import clip
        import torch
        if clip.MODEL!='ViT-B-32' or clip.PONDERI!='laion2b_s34b_b79k':raise ValueError('CLIP_CONFIG_MISMATCH')
        cache=Path(os.environ.get('HF_HOME','/opt/hf'))/'hub/models--laion--CLIP-ViT-B-32-laion2B-s34B-b79K'
        if (cache/'refs/main').read_text().strip()!=CLIP_REV:raise ValueError('CLIP_REVISION_MISMATCH')
        weight=cache/'snapshots'/CLIP_REV/'open_clip_model.safetensors'
        if file_sha(weight)!='ac4f8c4b88af6d963118cbf40ad93176d092abbedfcb752601ae1866352656e6':raise ValueError('CLIP_WEIGHT_HASH_MISMATCH')
        self.adapter=clip
        self.model,self.preprocess,self.tokenizer=clip._model()
        torch.set_num_threads(int(os.environ.get('MUSE_THREADS','2')))

    def images(self,images):
        return Vectors(self.space,self.adapter.vectori_imagine(images))

    def texts(self,texts):
        if not texts or any(not t.strip() for t in texts):raise ValueError('EMPTY_TEXT')
        return Vectors(self.space,self.adapter.vectori_text(texts))


def audio_input(path,start=0.0,end=None):
    """Return exactly 480000 mono samples, with explicitly recorded zero padding."""
    import soundfile as sf
    from scipy.signal import resample_poly
    if Path(path).stat().st_size>20*1024*1024:raise ValueError('INVALID_AUDIO_SIZE')
    try:
        with sf.SoundFile(path) as f:
            if f.format not in ('WAV','MP3'):raise ValueError('INVALID_AUDIO_FORMAT')
            rate=f.samplerate;channels=f.channels;duration=len(f)/rate
            if not 5<=duration<=30 or not 1<=channels<=8:raise ValueError('INVALID_AUDIO_DURATION_OR_CHANNELS')
            end=min(duration,10.0) if end is None else end
            if not math.isfinite(start) or not math.isfinite(end) or not(0<=start<end<=duration) or end-start>10:raise ValueError('INVALID_AUDIO_SEGMENT')
            if end-start<0.1:raise ValueError('INVALID_AUDIO_SEGMENT')
            begin_frame=round(start*rate);end_frame=round(end*rate)
            f.seek(begin_frame);samples=f.read(end_frame-begin_frame,dtype='float32',always_2d=True)
    except (RuntimeError, OSError) as e:raise ValueError('INVALID_AUDIO') from e
    mono=samples.mean(axis=1,dtype=np.float32)
    if not np.isfinite(mono).all():raise ValueError('INVALID_AUDIO_NONFINITE')
    rms=float(np.sqrt(np.mean(mono.astype(np.float64)**2)))
    if rms<1e-6:raise ValueError('UNINFORMATIVE_AUDIO_SILENCE')
    divisor=math.gcd(rate,48000)
    converted=resample_poly(mono,48000//divisor,rate//divisor).astype(np.float32)
    converted=converted[:480000];padding=480000-len(converted)
    final=np.pad(converted,(0,padding),mode='constant')
    return final,{'source_sha256':file_sha(path),'source_rate':rate,'channels':channels,
                  'duration_s':duration,'start_frame':begin_frame,'end_frame':end_frame,
                  'selected_start_s':start,'selected_end_s':end,'mono':'arithmetic channel mean',
                  'resampler':'scipy.signal.resample_poly; Kaiser default','target_rate':48000,
                  'samples':len(final),'zero_padding_samples':padding,'rms':rms,
                  'waveform_sha256':hashlib.sha256(final.tobytes()).hexdigest()}


class ClapEncoder:
    space=CLAP_SPACE

    def __init__(self):
        runtime_environment()
        import torch
        from transformers import ClapModel,ClapProcessor
        torch.set_num_threads(int(os.environ.get('MUSE_THREADS','2')))
        directory=Path(os.environ.get('MUSE_MODEL_ROOT','/models'))/'clap'
        self.processor=ClapProcessor.from_pretrained(directory,local_files_only=True)
        # The only accepted weights are our hash-checked pinned official model.
        expected=json.loads((directory/'source_manifest.json').read_text())
        if expected['revision']!=CLAP_REV:raise ValueError('CLAP_REVISION_MISMATCH')
        weight=directory/'pytorch_model.bin'
        digest=next(r['sha256'] for r in expected['files'] if r['file']=='pytorch_model.bin')
        if file_sha(weight)!=digest:raise ValueError('CLAP_WEIGHT_HASH_MISMATCH')
        self.model=ClapModel.from_pretrained(directory,local_files_only=True,weights_only=True).eval()

    def texts(self,texts):
        import torch
        inputs=self.processor(text=texts,padding=True,return_tensors='pt')
        with torch.inference_mode():values=self.model.get_text_features(**inputs).float().cpu().numpy()
        return Vectors(self.space,unit(values))

    def audio(self,samples):
        import torch
        if samples.shape!=(480000,) or not np.isfinite(samples).all():raise ValueError('INVALID_PREPARED_AUDIO')
        inputs=self.processor(audios=[samples],sampling_rate=48000,return_tensors='pt',padding='pad',truncation='rand_trunc')
        with torch.inference_mode():values=self.model.get_audio_features(**inputs).float().cpu().numpy()
        return Vectors(self.space,unit(values))


def audio_bridge(audio:Vectors,descriptions:Vectors,visual:Vectors,bank,top_n=3,temperature=.07):
    if audio.space!=CLAP_SPACE or descriptions.space!=CLAP_SPACE or visual.space!=CLIP_SPACE:raise ValueError('INCOMPATIBLE_BRIDGE_SPACES')
    if len(bank)!=len(descriptions.values) or len(bank)!=len(visual.values) or not 1<=top_n<=len(bank) or temperature<=0:raise ValueError('INVALID_BRIDGE_CONFIG')
    scores=cosine(audio,descriptions)[0]
    order=sorted(range(len(bank)),key=lambda i:(-float(scores[i]),bank[i]['id']))[:top_n]
    selected=scores[order].astype(np.float64);weights=np.exp((selected-selected.max())/temperature);weights/=weights.sum()
    query=Vectors(CLIP_SPACE,unit(weights@visual.values[order]))
    trace=[{'id':bank[i]['id'],'sound':bank[i]['sound'],'visual':bank[i]['visual'],'cosine':float(scores[i]),'weight':float(w)} for i,w in zip(order,weights)]
    return query,{'matches':trace,'weight_interpretation':'Relative mixing weights, not emotion probabilities','top_score_margin':float(selected[0]-selected[1]) if len(selected)>1 else None,'weak_margin':bool(len(selected)>1 and selected[0]-selected[1]<.01)}


def image_scores(query:Vectors,collection:Vectors,query_hsv,histograms,alpha):
    if query.space!=CLIP_SPACE or collection.space!=CLIP_SPACE:raise ValueError('INCOMPATIBLE_IMAGE_SPACES')
    if not np.isfinite(alpha) or not 0<=alpha<=1:raise ValueError('INVALID_ALPHA')
    semantic=(1+cosine(query,collection)[0])/2
    chromatic=1-np.abs(histograms-query_hsv).sum(axis=1)/2
    combined=(1-alpha)*semantic+alpha*chromatic
    return semantic,chromatic,combined
