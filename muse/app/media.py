"""Bounded source decode and lossless, metadata-free personal derivatives."""
import hashlib
import io
from pathlib import Path
import tempfile
from PIL import Image,UnidentifiedImageError
from muse.encoders import image_input
from muse.app.models import AppError

MAX_BYTES=10*1024*1024


def prepare(raw):
    if not raw or len(raw)>MAX_BYTES:raise AppError('INVALID_MEDIA','Fotografia trebuie să aibă cel mult 10 MiB.')
    try:
        with Image.open(io.BytesIO(raw)) as source:
            if source.format not in ['JPEG','PNG'] or source.width*source.height>24_000_000 or getattr(source,'n_frames',1)!=1:
                raise AppError('INVALID_MEDIA','Acceptăm JPEG/PNG cu un singur cadru, de cel mult 24 megapixeli.')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'upload.source'
            path.write_bytes(raw)
            oriented = image_input(path)
        clean=Image.new('RGB',oriented.size);clean.paste(oriented)
        output=io.BytesIO();clean.save(output,format='PNG')
        return output.getvalue(),{'source_sha256':hashlib.sha256(raw).hexdigest(),
            'source_bytes':len(raw),'width':clean.width,'height':clean.height}
    except AppError:raise
    except (UnidentifiedImageError,OSError,ValueError,Image.DecompressionBombError) as error:
        raise AppError('INVALID_MEDIA','Fișierul nu este o fotografie JPEG/PNG validă.') from error


def read_upload(path,region=None):
    # The verified derivative can exceed the compressed source's 10 MiB limit.
    # It was already decoded/oriented by the shared source input adapter.
    with Image.open(path) as source:
        if source.format!='PNG' or source.mode!='RGB' or source.width*source.height>24_000_000:
            raise AppError('INVALID_MEDIA','Derivatul fotografiei nu are profilul așteptat.')
        source.load();image=source.copy()
    if region is not None:
        x1,y1,x2,y2=region
        if not(0<=x1<x2<=image.width and 0<=y1<y2<=image.height):raise AppError('INVALID_REGION','Regiunea este în afara fotografiei.')
        image=image.crop(region)
    return image
