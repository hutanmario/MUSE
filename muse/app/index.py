"""Immutable, resumable full-art index with the frozen shared M02 encoders."""
import json
import os
from pathlib import Path
import time
import numpy as np
from muse.encoders import ROOT,ClipEncoder,CLIP_SPACE,file_sha,image_input,hsv

MANIFEST=ROOT/'date/muse/manifest.json'
EXPECTED='0527599d35707113977612bc0b1f81f0af652fd4ebe16e0e179818c6d9a5498c'
DIRECTORY=Path(os.environ.get('MUSE_INDEX_DIR',ROOT/'date/muse-index'))


def save(path,value):
    temp=path.with_suffix(path.suffix+'.part');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2)+'\n');temp.replace(path)


def profile():
    frozen=json.loads((ROOT/'evaluare/muse/rulari/m02-20261021-01/profiles.json').read_text(encoding='utf-8'))
    # The receipt retains the original lab fingerprints. Validate the public
    # adapter implementations separately so the frozen artifact stays immutable.
    adapters = {
        "comun/clip.py": "08d000541c2828605a18c987eb074e419987de45a644dbdd87963aefc4a3ecca",
        "L3-descriptori/scripts/l3_descriptori.py": "9d86d590816b379a91c0432a2a9718012ca5b11332c960f01da8f44ad105c149"
    }
    for path, digest in adapters.items():
        if file_sha(ROOT / path) != digest:
            raise ValueError("PUBLIC_ADAPTER_DRIFT")
    return {'id':'muse-art-clip-hsv-v1','clip_space':CLIP_SPACE,'clip_dimension':512,
        'hsv_dimension':128,'hsv_bins':[8,4,4],'clip_norm':'L2','hsv_norm':'L1',
        'clip_revision':'1a25a446712ba5ee05982a381eed697ef9b435cf',
        'weight_sha256':frozen['clip']['weight_sha256'],
        'preprocess':'M02: oriented RGB, OpenCLIP bicubic resize224/center crop224/CLIP normalization',
        'media_profile':'cma-web-original-v1','manifest_sha256':EXPECTED,
        'encoder_source_sha256':file_sha(ROOT/'muse/encoders.py'),
        'adapter_sha256':frozen['clip']['adapter_sha256'],'hsv_source_sha256':frozen['hsv']['source_sha256']}


def load():
    receipt=json.loads((DIRECTORY/'index.json').read_text(encoding='utf-8'))
    if receipt['profile']!=profile() or file_sha(MANIFEST)!=EXPECTED:raise ValueError('INDEX_PROFILE_DRIFT')
    path=DIRECTORY/'art_vectors.npz'
    if file_sha(path)!=receipt['artifact_sha256']:raise ValueError('INDEX_HASH_MISMATCH')
    records=json.loads(MANIFEST.read_text(encoding='utf-8'))['records']
    with np.load(path,allow_pickle=False) as z:ids=z['artwork_ids'];C=z['clip'];H=z['hsv']
    if ids.tolist()!=[r['artwork_id'] for r in records] or C.shape!=(1500,512) or H.shape!=(1500,128):raise ValueError('INDEX_ID_MISMATCH')
    if not np.isfinite(C).all() or not np.allclose(np.linalg.norm(C,axis=1),1,atol=1e-4):raise ValueError('INVALID_CLIP_INDEX')
    if not np.isfinite(H).all() or np.any(H<0) or not np.allclose(H.sum(1),1,atol=1e-6):raise ValueError('INVALID_HSV_INDEX')
    return records,C,H,receipt


def main():
    DIRECTORY.mkdir(parents=True,exist_ok=True);tick=time.perf_counter()
    if file_sha(MANIFEST)!=EXPECTED:raise ValueError('CORPUS_DRIFT')
    records=json.loads(MANIFEST.read_text(encoding='utf-8'))['records'];identity=profile()
    for r in records:
        if file_sha(ROOT/r['media']['local_path'])!=r['media']['sha256']:raise ValueError('MEDIA_DRIFT')
    if (DIRECTORY/'index.json').exists():
        load();print('Existing 1500-art index verified; no encoding or writes',flush=True);return
    encoder=ClipEncoder();C=[];H=[];batches=[]
    # Use the same models, but encode every artwork here: independently verify
    # all first 100 against M02 rather than importing undocumented pilot state.
    for start in range(0,len(records),16):
        part=DIRECTORY/f'batch-{start:04d}.npz';batch=records[start:start+16]
        expected_ids=[r['artwork_id'] for r in batch]
        if part.exists():
            with np.load(part,allow_pickle=False) as z:
                assert z['artwork_ids'].tolist()==expected_ids
                assert str(z['profile_json'])==json.dumps(identity,sort_keys=True)
                c=z['clip'];h=z['hsv']
            reused=True;seconds=0
        else:
            t=time.perf_counter();images=[image_input(ROOT/r['media']['local_path']) for r in batch]
            c=encoder.images(images).values;h=np.asarray([hsv(i) for i in images],dtype=np.float32)
            with part.with_suffix('.part').open('wb') as f:
                np.savez_compressed(f,artwork_ids=np.array(expected_ids),clip=c,hsv=h,profile_json=json.dumps(identity,sort_keys=True))
            part.with_suffix('.part').replace(part);reused=False;seconds=time.perf_counter()-t
        C.extend(c);H.extend(h);batches.append({'start':start,'count':len(batch),'reused':reused,'seconds':seconds,'sha256':file_sha(part)})
        print('Art encoded',min(start+16,len(records)),'/1500',flush=True)
    C=np.asarray(C,dtype=np.float32);H=np.asarray(H,dtype=np.float32)
    with np.load(ROOT/'evaluare/muse/rulari/m02-20261021-01/pilot_vectors.npz',allow_pickle=False) as z:
        assert z['artwork_ids'].tolist()==[r['artwork_id'] for r in records[:100]]
        difference=float(np.max(np.abs(C[:100]-z['clip'])))
        assert difference<1e-5 and np.allclose(H[:100],z['hsv'],atol=1e-6)
    path=DIRECTORY/'art_vectors.npz'
    with path.with_suffix('.part').open('wb') as f:
        np.savez_compressed(f,artwork_ids=np.array([r['artwork_id'] for r in records]),clip=C,hsv=H)
    path.with_suffix('.part').replace(path)
    save(DIRECTORY/'index.json',{'status':'COMPLETE','corpus_id':'cma-20261021-v1','n':1500,
        'profile':identity,'artifact_sha256':file_sha(path),'batches':batches,
        'total_s':time.perf_counter()-tick,'pilot100_clip_max_abs':difference,
        'pilot100_hsv_match':True,'source':'Local full-art computation; not fashion vectors'})
    load();print('Full art index completed and checked against M02 pilot100',flush=True)


if __name__=='__main__':main()
