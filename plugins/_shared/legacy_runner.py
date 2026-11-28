"""Compatibility adapter: runs legacy scraper code in isolated scratch space.

This is plugin-side code; it has no database dependencies. Dependencies execute
under the selected plugin venv. Original legacy scripts are copied, not edited.
"""
from __future__ import annotations
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from event_text_parser import envelope_from_text
from quality_rules import apply_rules


def within(path,base):
    p=Path(path).resolve();b=Path(base).resolve()
    if not p.is_relative_to(b):raise ValueError('Path must remain inside '+str(b))
    return p


def main(argv):
    if len(argv)!=3:raise ValueError('Expected request.json response.json')
    request_path,response_path=map(Path,argv[1:])
    req=json.loads(request_path.read_text(encoding='utf8'))
    base=Path(req['project_root']).resolve();scratch=Path(req['scratch_dir']).resolve()
    if scratch.is_symlink():raise ValueError('Symlinked scratch folder refused')
    cfg=req['config'];pid=req['plugin_id']
    start=req['start_date'];end=req['end_date']
    if not re.fullmatch(r'\d{4}-\d{2}-\d{2}',start) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',end):
        raise ValueError('Invalid date range')
    if cfg.get('mode')=='manual_text':
        incoming=base/'incoming'
        filename=cfg.get('filename','facebook_raw.txt')
        if not re.fullmatch(r'[\w. -]+\.txt',filename,re.I):raise ValueError('Invalid incoming filename')
        source=within(incoming/filename,incoming)
        if not source.is_file():raise FileNotFoundError('Place your TXT at '+str(source))
        if source.stat().st_size>4_000_000:raise ValueError('Input text too large')
        raw=source.read_bytes()
    elif cfg.get('mode')=='bundled_scraper':
        plugin_dir=within(base/'plugins'/pid,base/'plugins')
        rel=cfg.get('script','source.py')
        if rel!='source.py':raise ValueError('Bundled scraper must be named source.py')
        script=within(plugin_dir/rel,plugin_dir)
        if not script.is_file() or script.is_symlink():raise FileNotFoundError('Bundled scraper missing: '+str(script))
        # Run a copy so writes beside __file__ cannot modify plugin source or
        # the original frozen OldSiteData files.
        copied=scratch/script.name;shutil.copy2(script,copied)
        output=scratch/'scraped_events.txt'
        flag=cfg.get('output_flag','--out')
        if flag not in ('--out','--output','-o'):raise ValueError('Unrecognized output option')
        args=[sys.executable,str(copied)]
        if cfg.get('lma'):
            args+=['--lma']
        args+=['--start',start,'--end',end,flag,str(output)]
        if cfg.get('lma'):
            blacklist=within(plugin_dir/'blacklist.txt',plugin_dir)
            if blacklist.is_file():
                bl_copy=scratch/'blacklist.txt';shutil.copy2(blacklist,bl_copy)
                args+=['--blacklist',str(bl_copy)]
        run=subprocess.run(args,cwd=scratch,stdin=subprocess.DEVNULL,
                           capture_output=True,timeout=int(cfg.get('script_timeout',220)))
        if run.returncode!=0:
            raise RuntimeError(f'Legacy scraper failed ({run.returncode}): '+run.stderr.decode('utf8',errors='replace')[-1200:])
        if not output.is_file():raise RuntimeError('Scraper reported success but did not write the output file')
        if output.stat().st_size>4_000_000:raise RuntimeError('Scraper text output too large')
        raw=output.read_bytes()
    else:raise ValueError('Unsupported plugin mode')
    env,issues,skipped=envelope_from_text(raw,'plugin:'+pid,start,end,req.get('timezone','America/New_York'))
    env['plugin_id']=pid;env['plugin_version']='0.2.4'
    apply_rules(env,issues,pid,cfg)
    env['parser_issues']=issues;env['skipped_lines']=skipped
    # Note: an empty successful result may indicate a scraper that has stopped
    # finding events. Manager reports it; it does not silently infer success.
    if not env['observations']:
        env['warnings'].append('Source yielded no events for the requested dates')
    response_path.write_text(json.dumps(env,ensure_ascii=False,indent=2)+'\n',encoding='utf8')


if __name__=='__main__':
    try:main(sys.argv)
    except Exception as exc:
        print(f'Plugin error: {exc}',file=sys.stderr)
        raise SystemExit(2)
