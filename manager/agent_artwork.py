"""Untrusted agent image candidates, held separately from approved thumbnails.

No network downloads are performed. An agent may attach staged image bytes to a
pending proposal, but only the localhost reviewer can promote a crop into media.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import secrets
import struct

from . import media_assets, storage

MAX_CROP_BYTES = 1_500_000
MAX_SOURCE_BYTES = 6_000_000
MAX_SOURCE_SIDE = 8000


def _dir(root, pid):
    if type(pid) is not int or not 0 < pid < 10**12:
        raise ValueError('Invalid proposal ID')
    return Path(root).resolve() / 'instance' / 'agent_uploads' / 'proposals' / str(pid)


def _image_dimensions(raw, mime, source=False):
    if mime == 'image/jpeg':
        w, h = media_assets.jpeg_dimensions(raw)
    elif source and mime == 'image/png':
        if len(raw)<45 or raw[:8]!=b'\x89PNG\r\n\x1a\n' or raw[12:16]!=b'IHDR':
            raise ValueError('Image is not a valid PNG header')
        w,h = struct.unpack('>II',raw[16:24])
        if not raw.endswith(b'IEND\xaeB`\x82'):
            raise ValueError('Source PNG is incomplete')
    elif source and mime == 'image/webp':
        if len(raw)<30 or raw[:4]!=b'RIFF' or raw[8:12]!=b'WEBP' or int.from_bytes(raw[4:8],'little')+8!=len(raw):
            raise ValueError('Image is not a valid WebP container')
        kind=raw[12:16]
        if kind==b'VP8X':
            if len(raw)<30:raise ValueError('Invalid WebP extended header')
            w=1+int.from_bytes(raw[24:27],'little');h=1+int.from_bytes(raw[27:30],'little')
        elif kind==b'VP8L':
            if len(raw)<25 or raw[20]!=0x2f:raise ValueError('Invalid WebP lossless header')
            b=raw[21:25];w=1+(((b[1]&0x3f)<<8)|b[0]);h=1+(((b[3]&0x0f)<<10)|(b[2]<<2)|((b[1]&0xc0)>>6))
        elif kind==b'VP8 ':
            if len(raw)<30 or raw[23:26]!=b'\x9d\x01\x2a':raise ValueError('Invalid WebP frame header')
            w=int.from_bytes(raw[26:28],'little') & 0x3fff
            h=int.from_bytes(raw[28:30],'little') & 0x3fff
        else:raise ValueError('Unsupported WebP frame format')
    else:
        raise ValueError('Use image/jpeg for crops; JPEG, PNG, or WebP for originals')
    if source:
        if not 1<=w<=MAX_SOURCE_SIDE or not 1<=h<=MAX_SOURCE_SIDE:
            raise ValueError('Original image dimensions exceed the permitted range')
    elif (w,h)!=(200,200):
        raise ValueError('Agent crop must be exactly 200 x 200 pixels')
    return w,h


def _write_atomic(path, data):
    path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_name(path.name+'.'+secrets.token_hex(8)+'.tmp')
    try:
        with temp.open('xb') as out:
            out.write(data);out.flush();os.fsync(out.fileno())
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def info(root,pid):
    folder=_dir(root,pid)
    try:meta=json.loads((folder/'metadata.json').read_text(encoding='utf-8'))
    except (OSError,ValueError):meta={}
    if not isinstance(meta,dict):meta={}
    result={'source_url':str(meta.get('source_url') or ''),'crop':None,'source':None}
    for name in ('crop','source'):
        item=meta.get(name)
        if not isinstance(item,dict):continue
        ext='.jpg' if item.get('mime')=='image/jpeg' else '.png' if item.get('mime')=='image/png' else '.webp'
        file=folder/(name+ext)
        if file.is_file() and 0 < file.stat().st_size <= (MAX_CROP_BYTES if name=='crop' else MAX_SOURCE_BYTES):
            result[name]={'path':file,'mime':item['mime'],'sha256':item.get('sha256',''),
                          'bytes':file.stat().st_size,'width':item.get('width'),'height':item.get('height')}
    return result


def upload(root,pid,kind,raw,mime,source_url=''):
    """Stage photo bytes for review only; not inserted into approved image media."""
    if kind not in ('crop','source'):raise ValueError('Unsupported artwork type')
    if not isinstance(raw,bytes):raise ValueError('Image upload must be binary')
    size_limit=MAX_CROP_BYTES if kind=='crop' else MAX_SOURCE_BYTES
    if not 100<=len(raw)<=size_limit:raise ValueError('Image too large or empty')
    mime=str(mime or '').lower().strip()
    w,h=_image_dimensions(raw,mime,source=(kind=='source'))
    if source_url:
        from . import event_extension
        source_url=event_extension.validated_url(source_url,'Original source image URL')
    folder=_dir(root,pid)
    saved=info(root,pid)
    digest=hashlib.sha256(raw).hexdigest()
    extension='.jpg' if mime=='image/jpeg' else '.png' if mime=='image/png' else '.webp'
    previous=[folder/(kind+ext) for ext in ('.jpg','.png','.webp')]
    _write_atomic(folder/(kind+extension),raw)
    for file in previous:
        if file.name!=kind+extension:file.unlink(missing_ok=True)
    meta={
        'source_url':source_url or saved['source_url'],
        'crop':({k:v for k,v in saved['crop'].items() if k!='path'} if saved['crop'] else None),
        'source':({k:v for k,v in saved['source'].items() if k!='path'} if saved['source'] else None),
    }
    meta[kind]={'mime':mime,'sha256':digest,'bytes':len(raw),'width':w,'height':h,'uploaded_at_utc':storage.utc_now()}
    _write_atomic(folder/'metadata.json',json.dumps(meta,ensure_ascii=False,indent=2).encode('utf8'))
    return {'proposal_id':pid,'staged':True,'kind':kind,'mime':mime,'bytes':len(raw),
            'sha256':digest,'width':w,'height':h,'source_url':meta['source_url'],
            'status':'awaiting human review'}


def promote_crop(root,pid,expected_sha256=None):
    """Human-only: transfer stored candidate through existing thumbnail validator."""
    import base64
    candidate=info(root,pid)['crop']
    if not candidate:raise ValueError('No agent thumbnail has been submitted for this proposal')
    raw=candidate['path'].read_bytes()
    if expected_sha256 is not None and hashlib.sha256(raw).hexdigest()!=expected_sha256:
        raise ValueError('Agent thumbnail changed since it was previewed; refresh the proposal')
    # Validate again. This produces the usual random managed JPEG filename.
    return media_assets.store_cropped_jpeg(root,'data:image/jpeg;base64,'+
                                              base64.b64encode(raw).decode('ascii'),'artist')
