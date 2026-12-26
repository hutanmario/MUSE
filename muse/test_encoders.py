import tempfile,unittest
from pathlib import Path
import numpy as np
from PIL import Image
from muse.encoders import (CLIP_SPACE,CLAP_SPACE,Vectors,cosine,unit,hsv,image_scores,
                          audio_bridge,audio_input,image_input)


def vector(space,index):
    x=np.zeros((1,512),dtype=np.float32);x[0,index]=1
    return Vectors(space,x)


class EncoderContractTests(unittest.TestCase):
    def test_matching_dimensions_do_not_allow_cross_model_dot_product(self):
        with self.assertRaisesRegex(ValueError,'INCOMPATIBLE'):
            cosine(vector(CLIP_SPACE,0),vector(CLAP_SPACE,0))

    def test_invalid_vectors_fail_instead_of_producing_rankings(self):
        for x in [np.zeros((1,512),dtype=np.float32),np.full((1,512),np.nan,dtype=np.float32),np.ones((1,511),dtype=np.float32)]:
            with self.subTest(shape=x.shape),self.assertRaises(ValueError):Vectors(CLIP_SPACE,x)
        with self.assertRaises(ValueError):unit(np.zeros(512))

    def test_bridge_transfers_visual_text_vector_instead_of_raw_audio_vector(self):
        audio=vector(CLAP_SPACE,0);sound=vector(CLAP_SPACE,0);visual=vector(CLIP_SPACE,37)
        output,trace=audio_bridge(audio,sound,visual,[{'id':'x','sound':'a sound','visual':'a painting'}],top_n=1)
        np.testing.assert_array_equal(output.values,visual.values)
        self.assertEqual(trace['matches'][0]['weight'],1)
        with self.assertRaises(ValueError):audio_bridge(visual,sound,visual,[{}],top_n=1)

    def test_hsv_and_alpha_on_hand_checked_colours(self):
        red=hsv(Image.new('RGB',(20,20),'red'));blue=hsv(Image.new('RGB',(20,20),'blue'))
        self.assertEqual(float(np.abs(red-blue).sum()),2)
        collection=Vectors(CLIP_SPACE,np.vstack([vector(CLIP_SPACE,0).values,vector(CLIP_SPACE,1).values]))
        c,h,mix=image_scores(vector(CLIP_SPACE,0),collection,red,np.vstack([red,blue]),.5)
        np.testing.assert_allclose(mix,[1,.25],atol=1e-6)
        for alpha in [float('nan'),-1,1.1]:
            with self.assertRaises(ValueError):image_scores(vector(CLIP_SPACE,0),collection,red,np.vstack([red,blue]),alpha)

    def test_exif_orientation_then_crop_and_invalid_region(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'oriented.jpg';im=Image.new('RGB',(80,40),'red');exif=im.getexif();exif[274]=6;im.save(path,exif=exif)
            self.assertEqual(image_input(path).size,(40,80))
            self.assertEqual(image_input(path,[0,0,20,50]).size,(20,50))
            for crop in [[0,0,70,20],[-1,0,1,1],[0,0,1.5,3],[2,2,2,4]]:
                with self.assertRaises(ValueError):image_input(path,crop)

    def test_transparent_input_has_explicit_white_background(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'transparent.png';Image.new('RGBA',(20,20),(0,0,255,0)).save(path)
            self.assertEqual(image_input(path).getpixel((0,0)),(255,255,255))

    def test_real_wav_resampling_zero_padding_and_segment_validation(self):
        import soundfile as sf
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'tone.wav';rate=44100;samples=.1*np.sin(2*np.pi*440*np.arange(5*rate)/rate)
            sf.write(path,np.column_stack([samples,samples]),rate)
            wave,info=audio_input(path)
            self.assertEqual(wave.shape,(480000,));self.assertEqual(info['zero_padding_samples'],240000)
            self.assertEqual(info['source_rate'],44100);self.assertEqual(info['channels'],2)
            self.assertTrue(np.all(wave[240000:]==0))
            with self.assertRaises(ValueError):audio_input(path,start=3,end=6)
            with self.assertRaises(ValueError):audio_input(path,start=float('nan'))

    def test_real_mp3_encode_and_decode(self):
        import soundfile as sf
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'tone.mp3';samples=.1*np.sin(2*np.pi*330*np.arange(240000)/48000)
            sf.write(path,samples,48000,format='MP3')
            wave,info=audio_input(path)
            self.assertEqual(wave.shape,(480000,));self.assertGreater(info['rms'],0)

    def test_silence_and_invalid_file_are_explicit_errors(self):
        import soundfile as sf
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'silence.wav';sf.write(path,np.zeros(240000),48000)
            with self.assertRaisesRegex(ValueError,'SILENCE'):audio_input(path)
            path.write_bytes(b'not audio')
            with self.assertRaisesRegex(ValueError,'INVALID_AUDIO'):audio_input(path)


if __name__=='__main__':unittest.main(verbosity=2)
