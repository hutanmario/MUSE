"""Local factual palettes, private photo comparisons, and in-memory exports."""
from functools import lru_cache
import io
import json
from pathlib import Path
from PIL import Image,ImageDraw,ImageFont,PngImagePlugin
from muse.encoders import ROOT
from muse.app.models import AppError
from muse.app.media import read_upload
from muse.app.exhibitions import art_path,PROFILE

FONTS=ROOT/'muse/app/static/fonts'


def palette(image):
    thumb=image.convert('RGB');thumb.thumbnail((160,160))
    q=thumb.quantize(colors=5,method=Image.Quantize.MEDIANCUT);colors=q.getpalette()
    counts=sorted(q.getcolors(),reverse=True);total=sum(n for n,_ in counts)
    return [{'hex':'#'+''.join(f'{c:02x}' for c in colors[index*3:index*3+3]),'share':n/total} for n,index in counts]


@lru_cache(maxsize=256)
def artwork_palette(path,sha):
    with Image.open(path) as image:return palette(image)


def comparison(store,identity,run_id):
    from muse.app.store import connection
    with connection() as conn,conn.transaction():
        store.locked_session(conn,identity)
        run=store.exhibitions.source(conn,identity,run_id);c=run['config'];upload_id=c.get('upload_id')
        if not upload_id:raise AppError('INVALID_MEDIA','Această căutare nu folosește o fotografie.',404)
        row=conn.execute('SELECT * FROM muse.app_upload WHERE session_id=%s AND upload_id=%s',(identity,upload_id)).fetchone()
        if not row:raise AppError('MEDIA_DELETED','Fotografia a fost ștearsă.',410)
        image=read_upload(store.upload_path(row),c.get('region'))
        image.thumbnail((1200,1200));buffer=io.BytesIO();image.save(buffer,format='PNG')
        return {'image_url':f'/api/sessions/{identity}/runs/{run_id}/comparison/image',
                'palette':palette(image),'region':c.get('region'),'width':image.width,'height':image.height},buffer.getvalue()


def export_data(row,run,view,receipt):
    configuration={k:v for k,v in run['config'].items() if k not in ['revision','upload_id','audio_id']}
    configuration.update({'photograph_used':bool(run['config'].get('upload_id')),
                          'audio_used':bool(run['config'].get('audio_id') and run['config'].get('beta',0)>0)})
    works=[{k:v for k,v in item.items() if k!='image_url'} for item in view['items']]
    return {'schema':'muse-exhibition-export-v1','exhibition_id':str(row['exhibition_id']),
        'exhibition_version':row['version'],'title':row['title'],'updated_at':str(row['updated_at']),
        'corpus_id':receipt['corpus_id'],'corpus_sha256':receipt['profile']['manifest_sha256'],
        'embedding_profile_id':receipt['profile']['id'],'artifact_sha256':receipt['artifact_sha256'],
        'audio_profile_id':run['result'].get('audio_profile_id'),'curation_profile':PROFILE,
        'configuration':configuration,'coherence':row['coherence'],'target_count':row['target_count'],
        'actual_count':len(works),'eligible_count':view['eligible_count'],'items':works,
        'private_media_included':False,'query_vectors_included':False}


def font(size,title=False):
    paths=list(FONTS.glob(('unbounded-' if title else 'bricolagegrotesque-')+'*.ttf'))
    if not paths:raise AppError('EXPORT_UNAVAILABLE','Fonturile locale pentru afiș nu sunt disponibile.',503)
    return ImageFont.truetype(str(paths[0]),size=size)


def wrap(draw,text,face,width):
    lines=[];line=''
    for word in str(text or '').split():
        if line and draw.textlength(line+' '+word,font=face)>width:lines.append(line);line=''
        # URLs and unusually long words also stay within the print column.
        for char in word:
            if draw.textlength(line+char,font=face)>width:
                lines.append(line);line=''
            line+=char
        line+=' '
    if line.strip():lines.append(line.strip())
    return lines or ['']


def poster(engine,data,private_photo=None):
    width=2400;margin=90;gap=48;cols=3;cell=(width-2*margin-2*gap)//3
    heading=font(64,True);name=font(30);body=font(24);credit=font(20)
    probe=ImageDraw.Draw(Image.new('RGB',(1,1)))
    title_lines=wrap(probe,data['title'],heading,width-2*margin)
    top=130+len(title_lines)*88+70
    cards=[]
    for item in data['items']:
        blocks=[(str(item['position']).zfill(2)+' / '+(item['title'] or 'Titlu indisponibil'),name,42),
                ((item['artist'] or 'Artist necunoscut')+' · '+(item['date_display'] or 'Datare indisponibilă'),body,34),
                ((item['technique'] or 'Tehnică indisponibilă'),credit,29),
                ('Cleveland Museum of Art · '+item['artwork_id']+' · '+item['license'],credit,29),
                (item['credit_line'] or 'Credit indisponibil în sursă',credit,29),
                (item['source_url'],credit,29)]
        lines=[(line,face,step) for text,face,step in blocks for line in wrap(probe,text,face,cell-12)]
        cards.append((art_path(engine,item['artwork_id']),lines))
    if private_photo is not None:
        cards.append((private_photo,[('Fotografia ta · inclusă explicit',name,42)]))
    heights=[]
    for start in range(0,len(cards),cols):heights.append(max(450+sum(step for _,_,step in lines)+52 for _,lines in cards[start:start+cols]))
    canvas=Image.new('RGB',(width,top+sum(heights)+80),'#090a09');draw=ImageDraw.Draw(canvas)
    draw.text((margin,38),'MUSE · PERSPECTIVA TA',font=body,fill='#ff49c1')
    y=100
    for line in title_lines:draw.text((margin,y),line,font=heading,fill='#efefe8');y+=88
    draw.text((margin,y+20),f"{data['actual_count']} opere · Cleveland Museum of Art · imagini CC0",font=body,fill='#bdb6c1')
    y=top
    for row_index,start in enumerate(range(0,len(cards),cols)):
        for column,(path,lines) in enumerate(cards[start:start+cols]):
            x=margin+column*(cell+gap)
            if isinstance(path,Image.Image):image=path.copy()
            else:
                with Image.open(path) as source:image=source.convert('RGB')
            image.thumbnail((cell,420));canvas.paste(image,(x+(cell-image.width)//2,y+(420-image.height)//2))
            ly=y+450
            for line,face,step in lines:draw.text((x,ly),line,font=face,fill='#efefe8');ly+=step
        y+=heights[row_index]
    info=PngImagePlugin.PngInfo();info.add_text('MUSE exhibition',json.dumps({**data,'private_media_included':private_photo is not None},ensure_ascii=False))
    output=io.BytesIO();canvas.save(output,format='PNG',pnginfo=info)
    return output.getvalue()
