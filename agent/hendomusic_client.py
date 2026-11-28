#!/usr/bin/env python3
"""Optional agent client for HendoMusic Manager, Python 3.10+.

Environment:
    HENDOMUSIC_API_URL=http://<manager-lan-ip>:8766
    HENDOMUSIC_API_TOKEN=<secret from Manager's instance/secrets>

This client cannot approve changes or access SQLite.
"""
from __future__ import annotations
import argparse
import json
import os
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


def main():
    parser=argparse.ArgumentParser(description='Example agent client for HendoMusic Manager API v1')
    sub=parser.add_subparsers(dest='action',required=True)
    for action in ('health','capabilities','workspaces'):
        sub.add_parser(action)
    for action in ('artists','venues'):
        p=sub.add_parser(action);p.add_argument('query')
    p=sub.add_parser('events');p.add_argument('workspace',type=int);p.add_argument('--query',default='')
    p=sub.add_parser('research-new');p.add_argument('workspace',type=int)
    p.add_argument('--limit',type=int,default=50);p.add_argument('--offset',type=int,default=0)
    p=sub.add_parser('research-queue');p.add_argument('workspace',type=int)
    p.add_argument('--limit',type=int,default=50);p.add_argument('--offset',type=int,default=0)
    p=sub.add_parser('research-existing')
    p.add_argument('--limit',type=int,default=50);p.add_argument('--offset',type=int,default=0)
    p=sub.add_parser('event');p.add_argument('id')
    p=sub.add_parser('observations');p.add_argument('id')
    p=sub.add_parser('artist');p.add_argument('id')
    p=sub.add_parser('venue');p.add_argument('id')
    p=sub.add_parser('proposals');p.add_argument('--status',default='pending')
    p=sub.add_parser('submit');p.add_argument('json_file',type=Path)
    args=parser.parse_args()
    url=os.environ.get('HENDOMUSIC_API_URL','http://127.0.0.1:8766').rstrip('/')
    token=os.environ.get('HENDOMUSIC_API_TOKEN','').strip()
    if not token:
        parser.error('Set HENDOMUSIC_API_TOKEN in the environment; never put it in the script')
    if not (url.startswith('http://') or url.startswith('https://')):
        parser.error('HENDOMUSIC_API_URL must use HTTP or HTTPS')
    mapping={
        'health':'/api/v1/health','capabilities':'/api/v1/capabilities',
        'workspaces':'/api/v1/workspaces','artists':'/api/v1/artists','venues':'/api/v1/venues',
        'events':'/api/v1/events','event':'/api/v1/events/','proposals':'/api/v1/proposals',
        'submit':'/api/v1/proposals',
        'research-new':'/api/v1/workspaces/',
        'research-queue':'/api/v1/workspaces/',
        'research-existing':'/api/v1/research/existing-artists',
        'artist':'/api/v1/artists/','venue':'/api/v1/venues/',
        'observations':'/api/v1/events/'
    }
    path=mapping[args.action];body=None;method='GET'
    if args.action in ('artists','venues'):path+='?'+urlencode({'q':args.query})
    elif args.action=='events':path+='?'+urlencode({'workspace':args.workspace,'q':args.query})
    elif args.action in ('research-new','research-queue'):
        path+=str(args.workspace)+'/new-artists?'+urlencode({'limit':args.limit,'offset':args.offset})
    elif args.action=='research-existing':
        path+='?'+urlencode({'limit':args.limit,'offset':args.offset})
    elif args.action in ('event','artist','venue'):path+=quote(args.id,safe='')
    elif args.action=='observations':path+=quote(args.id,safe='')+'/observations'
    elif args.action=='proposals':path+='?'+urlencode({'status':args.status})
    elif args.action=='submit':
        try:body=json.loads(args.json_file.read_text(encoding='utf8'))
        except (OSError,json.JSONDecodeError) as e:parser.error(f'Unable to load JSON file: {e}')
        method='POST'
    headers={'Authorization':'Bearer '+token,'Accept':'application/json'}
    data=json.dumps(body,ensure_ascii=False).encode('utf8') if body is not None else None
    if data is not None:headers['Content-Type']='application/json'
    req=Request(url+path,data=data,method=method,headers=headers)
    try:
        with urlopen(req,timeout=25) as response:
            result=json.loads(response.read().decode('utf8'))
    except HTTPError as e:
        try:detail=e.read().decode('utf8')
        except Exception:detail=''
        print(f'API error {e.code}: {detail}',file=sys.stderr);return 1
    except (URLError,TimeoutError) as e:
        print(f'Network error: {e}',file=sys.stderr);return 1
    print(json.dumps(result,indent=2,ensure_ascii=False))
    return 0

if __name__=='__main__':raise SystemExit(main())
