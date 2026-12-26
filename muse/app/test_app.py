"""Independent known examples for the M04 input/scoring/filter contract."""
import io
from pathlib import Path
import struct
import tempfile
import unittest
import zlib
import numpy as np
from PIL import Image
from pydantic import ValidationError
from muse.encoders import Vectors,CLIP_SPACE,image_scores
from muse.app.models import AppError,Filters,Search,eligible,translate
from muse.app.media import prepare,read_upload
from muse.app.engine import rrf


class InputTests(unittest.TestCase):
    def test_exif_orientation_and_no_metadata_in_derivative(self):
        image=Image.new('RGB',(7,3),'red');exif=Image.Exif();exif[274]=6;exif[315]='PRIVATE TEST AUTHOR'
        raw=io.BytesIO();image.save(raw,'JPEG',exif=exif)
        clean,meta=prepare(raw.getvalue())
        self.assertEqual((meta['width'],meta['height']),(3,7))
        with Image.open(io.BytesIO(clean)) as normalized:
            self.assertEqual(normalized.mode,'RGB');self.assertEqual(dict(normalized.getexif()),{})
            self.assertNotIn('exif',normalized.info)
        self.assertNotIn(b'PRIVATE TEST AUTHOR',clean)

    def test_transparency_composes_on_white_and_crop_is_same_pixels(self):
        image=Image.new('RGBA',(4,2),(255,0,0,0));image.putpixel((2,1),(0,0,255,255))
        source=io.BytesIO();image.save(source,'PNG');clean,_=prepare(source.getvalue())
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'image.png';path.write_bytes(clean)
            whole=read_upload(path);crop=read_upload(path,(2,1,3,2))
        self.assertEqual(whole.getpixel((0,0)),(255,255,255));self.assertEqual(crop.getpixel((0,0)),(0,0,255))

    def test_oversize_pixels_rejected_before_decode(self):
        image=Image.new('RGB',(1,1));output=io.BytesIO();image.save(output,'PNG');raw=bytearray(output.getvalue())
        raw[16:24]=struct.pack('>II',6000,4001);raw[29:33]=struct.pack('>I',zlib.crc32(raw[12:29]))
        with self.assertRaises(AppError) as caught:prepare(bytes(raw))
        self.assertEqual(caught.exception.code,'INVALID_MEDIA')

    def test_invalid_format_truncated_and_byte_limit(self):
        for raw in [b'not a photo',b'\xff\xd8\xff',b'x'*(10*1024*1024+1)]:
            with self.assertRaises(AppError):prepare(raw)
        out=io.BytesIO();Image.new('RGB',(2,2)).save(out,'GIF')
        with self.assertRaises(AppError):prepare(out.getvalue())

    def test_crop_cannot_leave_or_invert_image(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'x.png';Image.new('RGB',(4,3)).save(path)
            for crop in [(-1,0,2,2),(0,0,5,2),(1,1,1,2),(3,0,1,2)]:
                with self.assertRaises(AppError):read_upload(path,crop)

    def test_weights_crop_types_and_nonfinite_are_explicit(self):
        for payload in [dict(text='sky',alpha=.5),dict(text='sky',alpha=float('nan')),
                        dict(text='sky',alpha=0,region=(0,0,1,1)),dict(text='sky',alpha=0,revision=True)]:
            with self.assertRaises(ValidationError):Search.model_validate({'revision':0,**payload})

    def test_romanian_is_explicit_vocabulary(self):
        self.assertEqual(translate('  peisaj   montan ','ro'),'mountain landscape')
        self.assertEqual(translate('flowers','en'),'flowers')
        with self.assertRaises(AppError) as caught:translate('un peisaj neverificat','ro')
        self.assertEqual(caught.exception.code,'UNSUPPORTED_TEXT')


class RetrievalTests(unittest.TestCase):
    def test_mixed_global_winner_is_not_clip_top_one(self):
        # A matches subject but has disjoint hue; B balances both; C matches
        # hue exactly but has opposite subject. Hand scores at alpha=.5:
        # A=.5, B=.65, C=.5. Truncating to CLIP top1 misses B.
        q=Vectors(CLIP_SPACE,np.array([[1.,0.]+[0.]*510],dtype=np.float32))
        c=np.zeros((3,512),dtype=np.float32);c[0,0]=1;c[1,:2]=[.6,.8];c[2,0]=-1
        hist=np.zeros((3,128),dtype=np.float32);hist[0,1]=1;hist[1,:2]=[.5,.5];hist[2,0]=1
        qh=np.zeros(128,dtype=np.float32);qh[0]=1
        semantic,colour,mix=image_scores(q,Vectors(CLIP_SPACE,c),qh,hist,.5)
        np.testing.assert_allclose(mix,[.5,.65,.5],atol=1e-6)
        self.assertEqual(int(semantic.argmax()),0);self.assertEqual(int(mix.argmax()),1)
        self.assertTrue(np.array_equal(image_scores(q,Vectors(CLIP_SPACE,c),qh,hist,0)[2],semantic))
        self.assertTrue(np.array_equal(image_scores(q,Vectors(CLIP_SPACE,c),qh,hist,1)[2],colour))

    def test_temporal_intersection_bce_and_missing(self):
        records=[{'type':'Painting','artist_display':None,'date_start':-100,'date_end':20},
                 {'type':'Print','artist_display':'A','date_start':1900,'date_end':1920},
                 {'type':'Painting','artist_display':'B','date_start':None,'date_end':None}]
        self.assertEqual(eligible(records,Filters(year_from=20,year_to=20)),([0],1))
        self.assertEqual(eligible(records,Filters(year_from=-50,year_to=-1)),([0],1))
        self.assertEqual(eligible(records,Filters(artist='__unknown__')),([0],0))
        self.assertEqual(eligible(records,Filters(artwork_type='Painting')),([0,2],0))
        with self.assertRaises(ValidationError):Filters(year_from=2000,year_to=1800)

    def test_rrf_matches_hand_rank_arithmetic(self):
        ranking=rrf([['a','b','c'],['c','a','d']]);self.assertEqual([i for i,_ in ranking],['a','c','b','d'])
        self.assertAlmostEqual(dict(ranking)['a'],1/61+1/62)
        self.assertAlmostEqual(dict(ranking)['c'],1/63+1/61)


if __name__=='__main__':unittest.main()
