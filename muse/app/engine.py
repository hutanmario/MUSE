"""Exact retrieval over all eligible artworks; shared CLIP/HSV and course RRF."""
import importlib.util
import time
import numpy as np
from muse.encoders import ROOT,ClipEncoder,Vectors,CLIP_SPACE,image_input,hsv,image_scores,unit,cosine
from muse.app.index import load
from muse.app.models import AppError,eligible,translate
from muse.app.media import read_upload
from muse.app.audio import AudioChannel


def rrf(lists):
    path=ROOT/'L7-hibrid/scripts/rrf.py'
    spec=importlib.util.spec_from_file_location('muse_course_rrf',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module.fuziune_rrf(lists,k=60)


class Engine:
    def __init__(self):
        self.records,self.C,self.H,self.receipt=load()
        self.positions={r['artwork_id']:i for i,r in enumerate(self.records)}
        self.encoder=ClipEncoder()
        self.audio=AudioChannel()

    def validate_text(self,request):
        if request.mode=='metadata':return request.text
        text=translate(request.text,request.language)
        if text and len(self.encoder.tokenizer.encode(text))>75:
            raise AppError('UNSUPPORTED_TEXT','Textul depășește contextul modelului; folosește o descriere mai scurtă.')
        return text

    def search(self,request,upload_path,store,progress=lambda _:None,audio_upload=None):
        start=time.perf_counter();translated=self.validate_text(request)
        indices,unknown_dates=eligible(self.records,request.filters)
        if not indices:raise AppError('NO_ELIGIBLE_ARTWORKS','Nicio operă nu respectă filtrele. Modifică explicit filtrele pentru o altă căutare.')
        identities=[self.records[i]['artwork_id'] for i in indices]
        semantic=chromatic=visual=combined=audio_scores=None;query=audio_query=None;qhist=None;image_ms=text_ms=0
        audio_detail=None;audio_timing={'audio_total_ms':0.,'audio_decode_ms':0.,'audio_inference_ms':0.,'audio_model_load_ms':0.}
        if request.mode!='metadata':
            progress('ENCODING');components=[]
            if upload_path is not None:
                tick=time.perf_counter()
                image=read_upload(upload_path,request.region)
                qimage=self.encoder.images([image]);qhist=hsv(image);components.append(qimage.values[0])
                image_ms=(time.perf_counter()-tick)*1000
            if translated:
                tick=time.perf_counter();components.append(self.encoder.texts([translated]).values[0]);text_ms=(time.perf_counter()-tick)*1000
            progress('SCORING');tick=time.perf_counter()
            if components:
                query=Vectors(CLIP_SPACE,unit(np.mean(components,axis=0)))
                if qhist is not None:
                    semantic,chromatic,visual=image_scores(query,Vectors(CLIP_SPACE,self.C[indices]),qhist,self.H[indices],request.alpha)
                else:semantic=(1+cosine(query,Vectors(CLIP_SPACE,self.C[indices]))[0])/2;visual=semantic
            scoring_ms=(time.perf_counter()-tick)*1000
            combined=visual
            if request.beta>0:
                if audio_upload is None:raise AppError('INVALID_AUDIO','Fișierul audio cerut nu este disponibil.')
                row,path=audio_upload
                audio_query,audio_detail,audio_timing=self.audio.analyze(row,path,request.audio_start,request.audio_end,self.encoder,store,progress)
                progress('SCORING');tick=time.perf_counter()
                audio_scores=(1+cosine(audio_query,Vectors(CLIP_SPACE,self.C[indices]))[0])/2
                combined=audio_scores if visual is None else (1-request.beta)*visual+request.beta*audio_scores
                scoring_ms+=(time.perf_counter()-tick)*1000
            tick=time.perf_counter()
            order=sorted(range(len(indices)),key=lambda j:(-float(combined[j]),identities[j]))
            scoring_ms+=(time.perf_counter()-tick)*1000
        else:order=[];scoring_ms=0
        metadata=store.metadata_search(request.text,identities) if request.mode in ['metadata','rrf'] else []
        metadata_scores=dict(metadata);rrf_scores={}
        if request.mode=='rrf':
            fusion=rrf([[identities[j] for j in order[:50]],[i for i,_ in metadata[:50]]])
            ordered_ids=[i for i,_ in fusion];rrf_scores=dict(fusion)
        elif request.mode=='metadata':ordered_ids=[i for i,_ in metadata]
        else:ordered_ids=[identities[j] for j in order]
        local={identity:n for n,identity in enumerate(identities)};results=[]
        for identity in ordered_ids[:request.top_k]:
            index=self.positions[identity];record=self.records[index];j=local[identity]
            c=float(semantic[j]) if semantic is not None else None
            h=float(chromatic[j]) if chromatic is not None else None
            v=float(visual[j]) if visual is not None else None
            a=float(audio_scores[j]) if audio_scores is not None else None
            total=float(combined[j]) if combined is not None else None
            results.append({'artwork_id':identity,'title':record['title'],'artist':record['artist_display'],
                'date_display':record['date_display'],'date_start':record['date_start'],'date_end':record['date_end'],
                'type':record['type'],'technique':record['technique'],'credit_line':record['credit_line'],
                'license':record['license'],'source_url':record['source_url'],
                'image_url':'/api/artworks/'+identity+'/image','media_sha256':record['media']['sha256'],
                'scores':{'clip':c,'hsv':h,'visual':v,'audio':a,'combined':total,'metadata':metadata_scores.get(identity),'rrf':rrf_scores.get(identity)},
                'score':rrf_scores.get(identity) if request.mode=='rrf' else metadata_scores.get(identity) if request.mode=='metadata' else total})
        return {'results':results,'eligible_count':len(indices),'returned':len(results),
            'unknown_dates_excluded':unknown_dates,'filters_applied_before_ranking':True,
            'corpus_id':self.receipt['corpus_id'],'corpus_sha256':self.receipt['profile']['manifest_sha256'],
            'profile_id':self.receipt['profile']['id'],'artifact_sha256':self.receipt['artifact_sha256'],
            'configuration':request.model_dump(mode='json'),'semantic_text':translated if request.mode!='metadata' else None,
            'semantic_mix':'equal image/text normalized vectors, then L2' if upload_path and translated else 'single available modality' if query is not None else 'no image/text modality',
            'audio':audio_detail,'audio_profile_id':self.audio.profile['id'] if audio_detail else None,
            'rrf':{'k':60,'depth_per_channel':50} if request.mode=='rrf' else None,
            'query_vectors':{'clip':query.values[0].tolist() if query is not None else None,
                             'hsv':qhist.tolist() if qhist is not None else None,
                             'audio_clip':audio_query.values[0].tolist() if audio_query is not None else None},
            'timing':{'image_decode_inference_ms':image_ms,'text_inference_ms':text_ms,
                      **audio_timing,'scoring_ms':scoring_ms,'worker_total_ms':(time.perf_counter()-start)*1000},
            'score_interpretation':'Similarity/ranking score, not probability; alpha initial, not optimized'}
