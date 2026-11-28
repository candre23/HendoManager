"""Build-time public branding. User-owned overrides live outside application files."""
from __future__ import annotations
import html
import json
import shutil
from pathlib import Path


def _file(source, root, name, default=None):
    local=Path(root)/'instance'/'site_theme'/name
    if local.is_file():return local
    return Path(source)/(default or name)


def _read(path):
    if path.stat().st_size>1_000_000:raise ValueError(f'Website template too large: {path.name}')
    return path.read_text(encoding='utf-8-sig')


def branding(source, root):
    base=json.loads(_read(Path(source)/'branding.json'))
    local=Path(root)/'instance/site_theme/branding.json'
    if local.is_file():
        override=json.loads(_read(local))
        if not isinstance(override,dict) or any(k not in base for k in override):raise ValueError('Unknown website branding setting')
        base.update(override)
    if any(not isinstance(v,str) or len(v)>2000 for v in base.values()):raise ValueError('Website branding values must be text')
    if not base['site_name'].strip() or not base['title'].strip():raise ValueError('Website name and title are required')
    return base


def render(source, root, config=None):
    config=config or branding(source,root)
    page=_read(Path(source)/'index.html')
    clacks=config['clacks'].strip()
    metadata=('<meta http-equiv="X-Clacks-Overhead" content="'+html.escape(clacks,quote=True)+'">') if clacks else ''
    fields={'SITE_METADATA':metadata,'SITE_TITLE':html.escape(config['title']),
            'SITE_DESCRIPTION':html.escape(config['description'],quote=True),
            'SITE_HEADER':_read(_file(source,root,'header.html')).strip(),
            'SITE_FOOTER':_read(_file(source,root,'footer.html')).strip()}
    # HTML fragments are local, trusted operator-authored templates, never scraped content.
    import re
    return re.sub(r'<!-- (SITE_[A-Z]+) -->',lambda m:fields[m[1]],page)


def stylesheet(source,root):
    default=_read(Path(source)/'theme.css')
    local=Path(root)/'instance/site_theme/theme.css'
    return default+'\n'+_read(Path(source)/'site.css')+'\n'+(_read(local)+'\n' if local.is_file() else '')


def copy_assets(source,root,destination):
    # Stable public logo filename is kept for old event packages and SFTP clients.
    for name,default,target in [('logo.png','images/hendomusic-logo.png','images/hendomusic-logo.png'),
                                ('favicon.png','favicon.png','favicon.png')]:
        shutil.copy2(_file(source,root,name,default),Path(destination)/target)
    shutil.copy2(Path(source)/'images/placeholder.svg',Path(destination)/'images/placeholder.svg')
