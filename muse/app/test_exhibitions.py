"""Known counterexamples and invariants; actual API/inference checked separately."""
import unittest
from types import SimpleNamespace
import numpy as np
from PIL import Image
from pydantic import ValidationError
from muse.app.exhibitions import select,ExhibitionCreate,ExhibitionEdit
from muse.app.presentation import palette,wrap,font
from PIL import ImageDraw


class ExhibitionTests(unittest.TestCase):
    def engine(self):
        return SimpleNamespace(positions={'a':0,'b':1,'c':2,'d':3},
            C=np.array([[1.,0],[.999,.0447],[-1.,0],[0,1.]],dtype=np.float32),
            records=[{'artist_display':a} for a in ['Same','Same','Other',None]])

    def test_relevance_endpoint_and_deterministic_tie(self):
        e=self.engine();scores={'a':.9,'b':.9,'c':.2,'d':.4}
        self.assertEqual(select(e,list(scores),scores,4,1),['a','b','d','c'])

    def test_diversity_endpoint_rejects_near_duplicate(self):
        e=self.engine();scores={'a':1.,'b':.99,'c':.3,'d':.5}
        chosen=select(e,list(scores),scores,1,0,fixed=['a'])
        self.assertEqual(chosen,['c'])

    def test_replacement_excludes_every_selected_and_removed_id(self):
        e=self.engine();scores={'a':1.,'b':.99,'c':.3,'d':.5}
        self.assertEqual(select(e,list(scores),scores,1,1,fixed=['a','b'],excluded=['d']),['c'])

    def test_all_candidates_can_exhaust_without_duplicates_or_relaxing(self):
        e=self.engine();scores={'a':1.,'b':.99,'c':.3,'d':.5}
        self.assertEqual(select(e,['a','b'],scores,8,.5,fixed=['a']),['b'])
        self.assertEqual(select(e,['a'],scores,1,1,fixed=['a']),[])

    def test_nan_and_invalid_sizes_and_unknown_fields_are_rejected(self):
        base={'revision':1,'run_id':'00000000-0000-0000-0000-000000000001'}
        for extra in [{'coherence':float('nan')},{'target_count':5},{'target_count':9},{'revision':True},{'extra':1}]:
            with self.assertRaises(ValidationError):ExhibitionCreate(**{**base,**extra})

    def test_action_and_version_contract(self):
        for data in [{'version':0,'action':'pin'},{'version':1,'action':'replace-all'},{'version':1,'action':'pin','injected_sql':'x'}]:
            with self.assertRaises(ValidationError):ExhibitionEdit(revision=0,**data)

    def test_palette_is_real_pixels_and_does_not_modify_source(self):
        image=Image.new('RGB',(10,10),'red');before=image.tobytes();colors=palette(image)
        self.assertEqual(colors,[{'hex':'#ff0000','share':1.}]);self.assertEqual(image.tobytes(),before)

    def test_print_wrap_contains_every_nonspace_character_and_fits_column(self):
        draw=ImageDraw.Draw(Image.new('RGB',(1,1)));face=font(20)
        value='Titlu foarte lung, cu diacritice: șțăîâ https://example.org/'+('abcdef'*25)
        lines=wrap(draw,value,face,250)
        self.assertEqual(''.join(''.join(lines).split()),''.join(value.split()))
        self.assertTrue(all(draw.textlength(s.strip(),font=face)<=250 for s in lines))


if __name__=='__main__':unittest.main()
