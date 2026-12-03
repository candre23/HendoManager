"""Editable overlapping scraper groups, independent of plugin manifests."""
from __future__ import annotations
import json, os, re, tempfile, threading, uuid
from pathlib import Path
from .plugin_runner import discover_plugins

_LOCK=threading.RLock()
_REL=Path('instance/config/plugin_groups.json')
_ID=re.compile(r'^[a-z][a-z0-9_-]{1,40}$')

def _scrapers(root):
    return {p['id']:p for p in discover_plugins(root)}

def load(root):
    root=Path(root).resolve();path=root/_REL
    if not path.exists():
        with _LOCK:
            if not path.exists():
                data={'version':1,'groups':[{'id':'weekly','name':'Weekly',
                      'plugins':[pid for pid,p in _scrapers(root).items() if p.get('legacy_enabled',True)]}]}
                _write(root,data)
                return data
    if path.is_symlink() or path.stat().st_size>128000:raise ValueError('Invalid scraper group settings')
    try:data=json.loads(path.read_text(encoding='utf-8'))
    except (ValueError,OSError) as exc:raise ValueError('Cannot read scraper groups') from exc
    if not isinstance(data,dict) or data.get('version')!=1 or not isinstance(data.get('groups'),list) or len(data['groups'])>40:
        raise ValueError('Invalid scraper group configuration')
    groups=[];seen=set()
    for g in data['groups']:
        if not isinstance(g,dict):raise ValueError('Invalid scraper group')
        gid,name,members=g.get('id'),g.get('name'),g.get('plugins')
        if not isinstance(gid,str) or not _ID.fullmatch(gid) or gid in seen:raise ValueError('Invalid scraper group ID')
        if not isinstance(name,str) or not name.strip() or len(name.strip())>80:raise ValueError('Invalid group name')
        if not isinstance(members,list) or len(members)>500 or any(not isinstance(x,str) or not _ID.fullmatch(x) for x in members) or len(members)!=len(set(members)):
            raise ValueError('Invalid group members')
        groups.append({'id':gid,'name':'Weekly' if gid=='weekly' else name.strip(),'plugins':members[:]});seen.add(gid)
    if 'weekly' not in seen:raise ValueError('Weekly group missing')
    return {'version':1,'groups':groups}

def resolve(root,gid='weekly'):
    for group in load(root)['groups']:
        if group['id']==gid:return group
    raise ValueError('Unknown scraper group')

def _write(root,data):
    dest=Path(root).resolve()/_REL;dest.parent.mkdir(parents=True,exist_ok=True)
    if dest.is_symlink() or dest.parent.is_symlink():raise ValueError('Unsafe group settings path')
    tmp=None
    try:
        with tempfile.NamedTemporaryFile('w',encoding='utf8',prefix='.groups_',suffix='.tmp',dir=dest.parent,delete=False) as f:
            tmp=Path(f.name);json.dump(data,f,indent=2,ensure_ascii=False);f.write('\n')
        os.replace(tmp,dest)
    finally:
        if tmp is not None and tmp.exists():tmp.unlink()

def save(root,gid,name,members):
    if not isinstance(members,list) or not isinstance(name,str) or not name.strip() or len(name.strip())>80:raise ValueError('Invalid group details')
    known=_scrapers(root);members=list(dict.fromkeys(members))
    if any(x not in known for x in members):raise ValueError('Group includes an unknown scraper')
    with _LOCK:
        data=load(root);groups=data['groups']
        if gid=='new':
            if len(groups)>=40:raise ValueError('Maximum 40 groups')
            if any(g['name'].casefold()==name.strip().casefold() for g in groups):raise ValueError('Group name already exists')
            gid='group_'+uuid.uuid4().hex[:16]
            groups.append({'id':gid,'name':name.strip(),'plugins':members})
        else:
            group=next((g for g in groups if g['id']==gid),None)
            if not group:raise ValueError('Unknown scraper group')
            name='Weekly' if gid=='weekly' else name.strip()
            if any(g['id']!=gid and g['name'].casefold()==name.casefold() for g in groups):raise ValueError('Group name already exists')
            group.update(name=name,plugins=members)
        _write(root,data)
    return gid

def delete(root,gid):
    if gid=='weekly':raise ValueError('Weekly group cannot be deleted')
    with _LOCK:
        data=load(root);n=len(data['groups'])
        data['groups']=[g for g in data['groups'] if g['id']!=gid]
        if len(data['groups'])==n:raise ValueError('Unknown scraper group')
        _write(root,data)
