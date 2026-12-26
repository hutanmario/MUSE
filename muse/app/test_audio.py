"""Numerical/media boundaries; real-model integration is verified separately."""
import io
import tempfile
import unittest
from pathlib import Path
import numpy as np
import soundfile as sf
from pydantic import ValidationError
from muse.app.audio import inspect_audio,segment_frames,decoder_interval
from muse.app.models import AppError,Search
from muse.encoders import CLAP_SPACE,CLIP_SPACE,Vectors,audio_bridge,audio_input,unit


def wav(samples,rate=22050,subtype='PCM_16'):
    output=io.BytesIO();sf.write(output,samples,rate,format='WAV',subtype=subtype);return output.getvalue()


class AudioTests(unittest.TestCase):
    def test_real_decode_stereo_resampling_and_padding(self):
        rate=22050;t=np.arange(rate*5)/rate
        samples=np.stack([.1*np.sin(2*np.pi*440*t),.2*np.sin(2*np.pi*660*t)],axis=1)
        raw=wav(samples);meta=inspect_audio(raw)
        self.assertEqual((meta['frames'],meta['rate'],meta['channels']),(110250,22050,2))
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'stereo.wav';path.write_bytes(raw)
            prepared,trace=audio_input(path,1,4)
        self.assertEqual(prepared.shape,(480000,))
        self.assertEqual(trace['zero_padding_samples'],336000)
        self.assertEqual(trace['start_frame'],22050);self.assertEqual(trace['end_frame'],88200)
        self.assertTrue(np.all(prepared[144000:]==0))
        self.assertGreater(trace['rms'],0)

    def test_formats_duration_rate_channels_and_nonfinite(self):
        invalid=[b'not audio',wav(np.zeros(8000*4),8000),wav(np.zeros(8000*31),8000),
                 wav(np.zeros(4000*5),4000),wav(np.zeros((8000*5,9)),8000),
                 wav(np.full(8000*5,np.nan),8000,'FLOAT')]
        flac=io.BytesIO();sf.write(flac,np.zeros(8000*5),8000,format='FLAC');invalid.append(flac.getvalue())
        for raw in invalid:
            with self.subTest(bytes=len(raw)),self.assertRaises(AppError):inspect_audio(raw)

    def test_silence_is_explicit_and_not_a_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'silence.wav';path.write_bytes(wav(np.zeros(8000*5),8000))
            with self.assertRaisesRegex(ValueError,'UNINFORMATIVE_AUDIO_SILENCE'):audio_input(path)

    def test_segment_bounds(self):
        row={'frames':220500,'rate':22050}
        self.assertEqual(segment_frames(row,1,4),(22050,88200,4.))
        for start,end in [(-1,3),(2,1),(0,10.1),(0,.05),(1,11),(float('nan'),4)]:
            with self.subTest(start=start,end=end),self.assertRaises(AppError):segment_frames(row,start,end)
        odd_rate={'frames':44101*5,'rate':44101}
        first,last,end=segment_frames(odd_rate,0,.1)
        self.assertEqual(decoder_interval(odd_rate,first,last,0,end),(0.,.1))

    def test_audio_zero_canonicalizes_before_audio_validation(self):
        base=Search(revision=0,text='landscape',alpha=0)
        ignored=Search(revision=0,text='landscape',alpha=0,beta=0,
                       audio_id='unavailable and invalid',audio_start=-100,audio_end='not an interval')
        self.assertEqual(base.model_dump(),ignored.model_dump())
        with self.assertRaises(ValidationError):Search(revision=0,alpha=0,beta=0,audio_id='ignored')

    def test_decimal_minimum_window_keeps_exact_source_frames(self):
        rate=22050;row={'frames':5*rate,'rate':rate}
        for start,end in [(.2,.3),(4.9,5.)]:
            first,last,_=segment_frames(row,start,end);a,b=decoder_interval(row,first,last)
            self.assertGreaterEqual(b-a,.1)
            self.assertEqual((round(a*rate),round(b*rate)),(first,last))
            with tempfile.TemporaryDirectory() as directory:
                path=Path(directory)/'tone.wav';t=np.arange(rate*5)/rate
                path.write_bytes(wav(.1*np.sin(2*np.pi*440*t),rate))
                prepared,meta=audio_input(path,a,b)
                self.assertEqual((meta['start_frame'],meta['end_frame']),(first,last))
                self.assertEqual(prepared.shape,(480000,))

    def test_modality_weights_and_unsupported_metadata(self):
        import uuid
        identity=uuid.uuid4()
        valid=Search(revision=0,alpha=0,audio_id=identity,beta=1)
        self.assertEqual(valid.audio_id,identity)
        invalid=[dict(alpha=0,audio_id=identity,beta=.5),dict(alpha=0,text='sky',beta=.5),
                 dict(alpha=0,text='sky',audio_id=identity,beta=.5,mode='metadata'),
                 dict(alpha=0,text='sky',audio_id=identity,beta=True),
                 dict(alpha=0,text='sky',audio_id=identity,beta=float('nan'))]
        for config in invalid:
            with self.subTest(config=config),self.assertRaises(ValidationError):Search(revision=0,**config)

    def test_bridge_known_weights_and_separate_spaces(self):
        e=np.eye(512,dtype=np.float32)
        descriptions=Vectors(CLAP_SPACE,np.array([e[0],.5*e[0]+np.sqrt(.75)*e[1],e[1]]))
        visual=Vectors(CLIP_SPACE,np.array([e[2],e[3],e[4]]))
        bank=[{'id':str(i),'sound':'s'+str(i),'visual':'v'+str(i)} for i in range(3)]
        query,trace=audio_bridge(Vectors(CLAP_SPACE,e[:1]),descriptions,visual,bank)
        weights=np.exp(np.array([0,-.5,-1])/.07);weights/=weights.sum()
        np.testing.assert_allclose([m['weight'] for m in trace['matches']],weights,atol=1e-7)
        np.testing.assert_allclose(query.values,unit(weights@visual.values),atol=1e-7)
        self.assertEqual(query.space,CLIP_SPACE)
        with self.assertRaisesRegex(ValueError,'INCOMPATIBLE_BRIDGE_SPACES'):
            audio_bridge(Vectors(CLIP_SPACE,e[:1]),descriptions,visual,bank)


if __name__=='__main__':unittest.main()
