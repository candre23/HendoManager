"""Read-only diagnostics for imported events and published content."""
from __future__ import annotations
import collections
import datetime as dt
import html.parser
import json
import re
from pathlib import Path
from . import storage
from .canonical import normalize_name


class LegacyHTMLCards(html.parser.HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.current_date=None;self.cards=[];self.card=None;self.capture=None;self.depth=0
    def handle_starttag(self,tag,attrs):
        att=dict(attrs); classes=att.get('class','').split()
        if tag=='h2' and 'date' in classes and att.get('data-date'):
            self.current_date=att['data-date']
        if tag=='div' and 'card' in classes and self.card is None:
            self.card={'date':self.current_date,'title':'','venue':'','time':'','image_url':''}
            self.depth=1
            return
        if self.card is None:return
        if tag=='div':self.depth+=1
        if tag=='img' and 'thumb' in classes:self.card['image_url']=att.get('src','')
        if tag=='p' and 'title' in classes:self.capture='title'
        elif tag=='div' and 'venue' in classes:self.capture='venue'
        elif tag=='div' and 'meta' in classes:self.capture='time'
        elif tag=='span' and 'town' in classes and self.capture=='venue':self.capture=None
        elif tag=='a' and 'badgelink' in classes and self.capture=='venue':self.capture=None
    def handle_data(self,data):
        if self.card is not None and self.capture:self.card[self.capture]+=data
    def handle_endtag(self,tag):
        if self.card is None:return
        if tag in ('p','div') and self.capture in ('title','venue','time'):
            # closing <a> doesn't end field; closing container does
            if (tag=='p' and self.capture=='title') or (tag=='div' and self.capture in ('venue','time')):self.capture=None
        if tag=='div':
            self.depth-=1
            if self.depth==0:
                for key in ('title','venue','time'):self.card[key]=' '.join(self.card[key].split())
                self.cards.append(self.card);self.card=None;self.capture=None


def _cards(root,start,end):
    candidates=list((root/'OldSiteData').glob('*.html'))
    selected=[]
    for path in sorted(candidates):
        if path.stat().st_size>10_000_000:continue
        parser=LegacyHTMLCards()
        try:
            parser.feed(path.read_text(encoding='utf-8-sig',errors='replace'))
            included=[card for card in parser.cards if card['date'] and start<=card['date']<=end]
            if included:selected.append((path,included))
        except Exception:continue
    if not selected:return None,[]
    # A generated weekly file covering this range is a better comparator than
    # summing overlapping HTML files (which would inflate published counts).
    path,cards=max(selected,key=lambda item:len(item[1]))
    return str(path),cards


def diagnostic_report(project_root,workspace_id=None):
    root=Path(project_root).resolve()
    dbfile=root/'instance'/'db'/'hendomusic.sqlite3'
    if not dbfile.is_file():raise FileNotFoundError(dbfile)
    with storage.open_database(dbfile) as db:
        storage.integrity_check(db)
        if db.execute('PRAGMA user_version').fetchone()[0]<4:raise RuntimeError('Run Phase 2B before auditing')
        if workspace_id is None:
            work=db.execute('SELECT id,start_date,end_date FROM workspaces ORDER BY id DESC LIMIT 1').fetchone()
        else:
            work=db.execute('SELECT id,start_date,end_date FROM workspaces WHERE id=?',(workspace_id,)).fetchone()
        if work is None:raise ValueError('No imported workspaces to audit')
        wid,start,end=work
        counts=dict(db.execute('SELECT review_state,COUNT(*) FROM workspace_events WHERE workspace_id=? GROUP BY review_state',(wid,)))
        rows=db.execute('''SELECT e.id,e.event_date,e.title,e.advertised_venue,e.start_time,
               we.review_state,COALESCE(o.source_key,''),COALESCE(r.warnings_json,'[]')
            FROM workspace_events we JOIN events e ON e.id=we.event_id
            LEFT JOIN event_observations eo ON eo.event_id=e.id
            LEFT JOIN observations o ON o.id=eo.observation_id
            LEFT JOIN observation_resolutions r ON r.observation_id=o.id
            WHERE we.workspace_id=? ORDER BY e.event_date,e.start_time,e.title''',(wid,)).fetchall()
        by_event=collections.defaultdict(lambda:{'sources':set(),'warnings':set(),'review_state':''})
        flagged=[];reasons=collections.Counter();srcs=collections.Counter()
        for eid,date,title,venue,time,state,src,raw in rows:
            event=by_event[eid];event['sources'].add(src);event['review_state']=state
            if src:srcs[src]+=1
            try:warns=json.loads(raw or '[]')
            except (TypeError,ValueError):warns=['malformed_warning_json']
            for reason in warns:
                event['warnings'].add(str(reason));reasons[str(reason)]+=1
            if state=='needs_review' and not any(row['event_id']==eid for row in flagged):
                flagged.append({'event_id':eid,'date':date,'title':title,'venue':venue,'start':time,'reasons':[]})
        flagged_reasons=collections.Counter()
        for item in flagged:
            item['reasons']=sorted(by_event[item['event_id']]['warnings'])
            flagged_reasons.update(item['reasons'])
        # Distinct source count is evidence of reconciliation, but 1/source does
        # not prove anything if the legacy list was previously deduplicated.
        source_overlap=collections.Counter(len(x['sources']) for x in by_event.values())
        sources=db.execute('''SELECT source_key,total_observations,total_issues,status FROM source_runs
                              WHERE workspace_id=? ORDER BY source_key''',(wid,)).fetchall()
        issue_rows=db.execute('''SELECT s.source_key,i.line_number,i.raw_text,i.reason
                FROM import_issues i JOIN source_runs s ON s.id=i.source_run_id
                WHERE s.workspace_id=? ORDER BY s.id,i.line_number LIMIT 200''',(wid,)).fetchall()
        published_file,published_cards=_cards(root,start,end)
        db_cards=db.execute('''SELECT e.event_date,e.title,e.advertised_venue FROM events e
                         JOIN workspace_events w ON w.event_id=e.id WHERE w.workspace_id=?''',(wid,)).fetchall()
        db_name_counts=collections.Counter((d,normalize_name(title)) for d,title,_ in db_cards)
        html_name_counts=collections.Counter((row['date'],normalize_name(row['title'])) for row in published_cards)
        # Directional only: title may differ after legacy CSV enrichment.
        missing_from_db=[];missing_from_html=[]
        for k,n in html_name_counts.items():
            for _ in range(max(0,n-db_name_counts.get(k,0))):
                if len(missing_from_db)<60:missing_from_db.append({'date':k[0],'title_key':k[1]})
        for k,n in db_name_counts.items():
            for _ in range(max(0,n-html_name_counts.get(k,0))):
                if len(missing_from_html)<60:missing_from_html.append({'date':k[0],'title_key':k[1]})
        report={'phase':'phase2c_readonly_audit','generated_at_utc':storage.utc_now(),
             'workspace':{'id':wid,'start_date':start,'end_date':end},
             'event_count':len(by_event),'workspace_review_states':counts,
             'source_observations_by_source':dict(srcs),'sources':[{'key':key,'observations':n,'issues':issues,'status':status} for key,n,issues,status in sources],
             'source_overlap_event_counts':{str(k):v for k,v in sorted(source_overlap.items())},
             'all_observation_warnings':dict(reasons),'review_reasons':dict(flagged_reasons),'flagged_events':flagged[:150],
             'parser_issues':[{'source':src,'line':ln,'text':txt,'reason':reason} for src,ln,txt,reason in issue_rows],
             'published_html':{'file':published_file,'cards_in_range':len(published_cards),
                  'editorial_title_discrepancies_html_only_sample':missing_from_db,
                  'editorial_title_discrepancies_db_only_sample':missing_from_html,
                  'comparison_limitation':'Titles can differ after legacy enrichment; differences are review hints, not missing-event proof.'},
             'interpretation':'A zero-duplicate result may reflect previously deduplicated input. Inspect source overlap and sample title differences before changing matching thresholds.',
             'database_integrity':'ok'}
    return report


def write_diagnostic(root,workspace_id=None):
    root=Path(root).resolve();report=diagnostic_report(root,workspace_id)
    location=root/'instance'/'reports'/f'phase2c_audit_workspace_{report["workspace"]["id"]}_{dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S_%fZ")}.json'
    location.parent.mkdir(parents=True,exist_ok=True)
    location.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf8')
    report['report_path']=str(location)
    return report
