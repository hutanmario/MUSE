"""Validated API inputs and explicit language support."""
import unicodedata
from typing import Literal
from uuid import UUID
from pydantic import BaseModel,ConfigDict,Field,StrictInt,model_validator

RO_VOCABULARY={
 'peisaj':'landscape','peisaj montan':'mountain landscape','munți':'mountains',
 'mare':'sea','ocean':'ocean','valuri':'ocean waves','apus':'sunset','apus de soare':'sunset',
 'pădure':'forest','copaci':'trees','flori':'flowers','grădină':'garden',
 'portret':'portrait','portret de femeie':'portrait of a woman','portret de bărbat':'portrait of a man',
 'pisică':'cat','pasăre':'bird','păsări':'birds','cal':'horse','oraș':'city',
 'natură statică':'still life','cafea':'coffee','cer înstelat':'starry sky','artă abstractă':'abstract art'
}


class AppError(Exception):
    def __init__(self,code,message,status=422):
        super().__init__(message);self.code=code;self.message=message;self.status=status


class InputModel(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)


class DeleteUpload(InputModel):
    revision:StrictInt=Field(ge=0)


class CompareAudio(InputModel):
    revision:StrictInt=Field(ge=0)
    left_run_id:UUID
    right_run_id:UUID


class Filters(InputModel):
    artwork_type:str|None=Field(default=None,max_length=80)
    artist:str|None=Field(default=None,max_length=500)
    year_from:StrictInt|None=Field(default=None,ge=-10000,le=9999)
    year_to:StrictInt|None=Field(default=None,ge=-10000,le=9999)

    @model_validator(mode='after')
    def ordered(self):
        if self.year_from is not None and self.year_to is not None and self.year_from>self.year_to:
            raise ValueError('Intervalul temporal are limite inversate.')
        return self


class Search(InputModel):
    revision:StrictInt=Field(ge=0)
    upload_id:UUID|None=None
    region:tuple[StrictInt,StrictInt,StrictInt,StrictInt]|None=None
    text:str=Field(default='',max_length=300)
    language:Literal['en','ro']='en'
    mode:Literal['semantic','metadata','rrf']='semantic'
    alpha:float=Field(default=.5,ge=0,le=1)
    audio_id:UUID|None=None
    audio_start:float=Field(default=0,ge=0)
    audio_end:float|None=None
    beta:float=Field(default=0,ge=0,le=1,strict=True)
    top_k:StrictInt=Field(default=10,ge=1,le=50)
    filters:Filters=Field(default_factory=Filters)

    @model_validator(mode='before')
    @classmethod
    def audio_zero(cls,value):
        if isinstance(value,dict) and value.get('beta',0)==0:
            value={**value,'audio_id':None,'audio_start':0,'audio_end':None}
        return value

    @model_validator(mode='after')
    def inputs(self):
        self.text=self.text.strip()
        if self.upload_id is None and not self.text and not(self.audio_id and self.beta>0):
            raise ValueError('INPUT_REQUIRED: încarcă o fotografie sau introdu text.')
        if self.region is not None and self.upload_id is None:
            raise ValueError('INVALID_REGION: regiunea cere o fotografie.')
        if self.upload_id is None and self.alpha!=0:
            raise ValueError('INVALID_WEIGHTS: HSV cere o fotografie; setează alpha=0.')
        if self.mode in ['metadata','rrf'] and not self.text:
            raise ValueError('INPUT_REQUIRED: modul ales cere text.')
        if self.mode=='metadata' and (self.upload_id is not None or self.alpha!=0):
            raise ValueError('INVALID_WEIGHTS: căutarea în metadate folosește numai text.')
        if self.beta>0 and self.audio_id is None:
            raise ValueError('INVALID_WEIGHTS: influența audio cere un fișier audio.')
        if self.audio_id and self.upload_id is None and not self.text and self.beta!=1:
            raise ValueError('INVALID_WEIGHTS: căutarea numai audio cere beta=1.')
        if self.mode=='metadata' and self.beta>0:
            raise ValueError('INVALID_WEIGHTS: căutarea lexicală nu folosește audio. Alege Semnificație sau Combinată.')
        return self


def translate(text,language):
    text=unicodedata.normalize('NFC',' '.join(text.split()))
    if not text:return ''
    if language=='en':return text
    value=RO_VOCABULARY.get(text.casefold())
    if value is None:raise AppError('UNSUPPORTED_TEXT','Formularea românească nu este în vocabular. Alege o expresie afișată sau scrie descrierea în engleză.')
    return value


def eligible(records,filters):
    found=[];unknown_dates=0
    temporal=filters.year_from is not None or filters.year_to is not None
    for i,r in enumerate(records):
        if filters.artwork_type and r['type']!=filters.artwork_type:continue
        if filters.artist=='__unknown__':
            if r['artist_display']:continue
        elif filters.artist and r['artist_display']!=filters.artist:continue
        if temporal:
            start,end=r['date_start'],r['date_end']
            if start is None or end is None:unknown_dates+=1;continue
            if filters.year_from is not None and end<filters.year_from:continue
            if filters.year_to is not None and start>filters.year_to:continue
        found.append(i)
    return found,unknown_dates
