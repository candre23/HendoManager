"""Consistent application shell: three weekly tabs, maintenance sidebar."""
from __future__ import annotations
import html
import re
from urllib.parse import urlencode

PRIMARY_LINKS = (
    ('1. Collect & deduplicate', '/workflow/collect'),
    ('2. Match & approve', '/workflow/review'),
    ('3. Complete & publish', '/workflow/finish'),
)
MAINTENANCE_LINKS = (
    ('Backups & restore', '/backups'),
    ('Scraper plugins / setup', '/plugins'),
    ('Workspaces & source runs', '/imports'),
    ('Metadata & event artwork', '/metadata'),
    ('Quick artist matches', '/metadata/matches'),
    ('Agent proposal history', '/agent/proposals'),
    ('Event review queue', '/review/queue'),
    ('Duplicate reconciliation', '/review/duplicates'),
    ('Imported event browser', '/review-events'),
    ('Event drafts', '/events'),
    ('Create event', '/events/new'),
    ('Venue aliases', '/review/venues'),
    ('Artist identity review', '/identity'),
    ('Retired legacy listings', '/identity/retired'),
    ('Shared-URL groups', '/metadata/url-groups'),
    ('Metadata edit history', '/metadata/history'),
    ('Review / merge history', '/review/history'),
    ('Parser issues', '/review-events/issues'),
    ('Event diagnostics', '/diagnostics'),
    ('Data quality', '/quality'),
    ('Legacy duplicate suggestions', '/review-events/duplicates'),
)
WORKSPACE_ROUTES = frozenset((route for _,route in PRIMARY_LINKS)) | frozenset((
    '/publish','/metadata','/metadata/matches','/metadata/url-groups','/metadata/history',
    '/review/queue','/review/duplicates','/review/venues','/review/history',
    '/review-events','/diagnostics','/agent/proposals',
))

STYLE = '''<style id="hm-global-nav-style">
:root{--hm-navy:#112f50;--hm-blue:#205985;--hm-accent:#2987b3;--hm-bg:#f1f5f9;--hm-border:#dbe4ee;--hm-muted:#61758c;
  color-scheme:light;font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif}
*,*::before,*::after{box-sizing:border-box}
html{font-size:16px}body{display:grid!important;grid-template-columns:238px minmax(0,1fr);align-items:start;
  margin:0!important;padding:0!important;max-width:none!important;min-height:100vh;background:var(--hm-bg)!important;
  color:#183047!important;font-family:Inter,ui-sans-serif,system-ui,-apple-system,"Segoe UI",sans-serif!important;font-size:15px!important}
#hm-global-nav{grid-column:1;grid-row:1;position:sticky;top:0;height:100vh;overflow:auto;margin:0;padding:24px 14px;
 background:var(--hm-navy);color:#f8fbff;border:0;box-shadow:3px 0 12px rgba(23,44,66,.09);z-index:5}
#hm-global-nav a{color:#d6e6f5;text-decoration:none;display:block;border-radius:8px;padding:11px 12px;
  font-size:14px;font-weight:550;line-height:1.35;border:1px solid transparent}
#hm-global-nav a:hover{background:#224567;color:#fff}
#hm-global-nav a[aria-current=page]{background:#e6f3ff;color:#123b63;font-weight:750;border-color:#b7d8ee}
#hm-global-nav .hm-brand{display:flex;align-items:center;gap:11px;padding:0 7px 23px;font-weight:750;font-size:20px;color:#fff;letter-spacing:-.02em}
#hm-global-nav .hm-mark{display:grid;place-items:center;width:34px;height:34px;border-radius:11px;background:#e5b348;color:#1e344b;font-weight:900;font-size:14px}
#hm-global-nav .hm-side-kicker{font-size:10px;text-transform:uppercase;letter-spacing:.13em;color:#8eafc7;padding:18px 12px 6px;font-weight:750}
#hm-global-nav .hm-nav-links{display:grid;gap:5px}
#hm-global-nav details{margin-top:18px;border-top:1px solid #31516d;padding-top:12px}
#hm-global-nav details summary{cursor:pointer;padding:10px 12px;font-weight:650;color:#dceaf6;border-radius:7px}
#hm-global-nav details summary:hover{background:#234a6f}
#hm-global-nav .hm-maintenance{display:grid;gap:2px;margin:4px 0}
#hm-global-nav .hm-maintenance a{font-size:13px;padding:8px 12px;color:#c1d5e6;font-weight:450}
#hm-global-nav .hm-local{color:#96aec3;font-size:11px;padding:17px 12px}
#hm-main{grid-column:2;grid-row:1;min-width:0;width:100%;max-width:1520px;margin:0 auto;padding:25px 34px 90px}
#hm-main h1{font-size:clamp(23px,2.1vw,32px);font-weight:750;color:#152f4c;letter-spacing:-.03em;margin:0 0 13px}
#hm-main h2{font-size:19px;letter-spacing:-.014em;color:#193956;margin:8px 0 14px}
#hm-main h3{font-size:16px;color:#1d405f}
#hm-main p{line-height:1.45}#hm-main a{color:#17638b}
#hm-main button,#hm-main .hm-button,#hm-main a.button{border:1px solid #1e507c;background:#245987;color:#fff;
 border-radius:8px;padding:9px 14px;min-height:37px;text-align:center;font-size:14px;font-weight:650;cursor:pointer;
 text-decoration:none;display:inline-flex;align-items:center;justify-content:center;gap:6px}
#hm-main button:hover:not(:disabled),#hm-main .hm-button:hover{background:#19436d;color:#fff}
#hm-main button.secondary,#hm-main .hm-secondary{background:#edf4fa;color:#1b5078;border:1px solid #c7dae9}
#hm-main button.secondary:hover,#hm-main .hm-secondary:hover{background:#dbe9f5;color:#173a5c}
#hm-main button.danger{background:#9a3944;border-color:#9a3944;color:#fff}
#hm-main button:disabled,#hm-main .hm-disabled{cursor:not-allowed;opacity:.58;background:#dce4eb!important;color:#516276!important;border:1px solid #c2cbd4!important}
#hm-main :is(input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=hidden]),textarea,select){
  font:inherit;color:#193149;background:#fff;border:1px solid #b9cbdc;border-radius:7px;min-height:37px;padding:8px 10px;max-width:100%}
#hm-main input:focus-visible,#hm-main select:focus-visible,#hm-main textarea:focus-visible,#hm-main button:focus-visible{outline:3px solid #68add9;outline-offset:2px}
#hm-main .box,#hm-main .card,#hm-main .match,#hm-main .prep-card{background:#fff;border:1px solid var(--hm-border);
 border-radius:11px;box-shadow:0 1px 3px rgba(20,48,75,.035);padding:14px 18px;margin:9px 0}
#hm-main .box p,#hm-main .card p{margin:7px 0}
#hm-main .hint,#hm-main .muted,#hm-main small{color:var(--hm-muted)}
#hm-main table{width:100%}#hm-main th{background:#f4f8fb;color:#234461;font-weight:700}
#hm-main th,#hm-main td{padding:9px 10px;border-bottom:1px solid #e8edf2}
#hm-main details summary{cursor:pointer}
#hm-main .prep-card .prep-person,#hm-main .agent-identity{line-height:1.4}
#hm-main .agent-image-grid{gap:10px;margin:6px 0}
#hm-main .agent-image-grid img,#hm-main .agent-existing{width:165px;height:165px}
#hm-main .agent-final-image{width:165px;height:165px}
#hm-main .agent-final-art{margin:6px 0;padding:12px}
#hm-main .agent-fields{gap:8px}
#hm-main .agent-field{margin:4px 0}
#hm-main .agent-edit{margin:7px 0}
/* Workflow screens */
.hm-step-heading{display:flex;align-items:center;margin:0 0 16px}
#hm-main .hm-step-heading h1{margin:5px 0 0}
.hm-step-heading p{color:var(--hm-muted);margin:5px 0}
.hm-step-kicker{font-size:11px;letter-spacing:.1em;text-transform:uppercase;font-weight:750;color:#477695}
.hm-workbar{background:#fff;border:1px solid var(--hm-border);padding:14px;border-radius:12px;margin:10px 0}
.hm-workbar-form{display:flex;gap:10px;align-items:flex-end;flex-wrap:wrap}
.hm-workbar-form label{display:grid;gap:5px;font-size:12px;color:#46617b;font-weight:650}
.hm-workbar-form select{min-width:230px}.hm-workbar-form input[type=date]{width:160px}
.hm-runline{display:flex;gap:16px;align-items:center;flex-wrap:wrap;font-size:12px;color:#5e748a;margin-top:10px}
.hm-inline-details summary{font-weight:650;color:#315e80}.hm-inline-details div{padding:8px 0;line-height:1.5}
.hm-error{color:#a43c46}.hm-kpis{display:flex;gap:10px;margin:12px 0 18px;flex-wrap:wrap}
.hm-kpi{display:flex;align-items:center;gap:9px;padding:10px 15px;background:#fff;border:1px solid var(--hm-border);border-radius:10px}
.hm-kpi strong{font-size:23px;font-weight:750;color:#1b527b}.hm-kpi span{font-size:12px;color:#6a7c8d}
.hm-work-section{margin:14px 0}.hm-section-top{display:flex;justify-content:space-between;align-items:center;gap:12px}
.hm-count{font-size:12px;color:#5d7891;font-weight:600}
.hm-work-section .box:first-of-type{margin-top:5px}
.hm-empty{background:#fff;border:1px dashed #afc4d7;border-radius:10px;padding:18px;color:#4e667d}
.hm-next{display:flex;justify-content:flex-end;padding:18px 0}
.hm-subtask{background:#fff;border:1px solid var(--hm-border);border-radius:10px;padding:12px 16px;margin:11px 0}
.hm-subtask>summary{font-size:15px;font-weight:700;color:#234664}
.hm-entity{margin:8px 0;border:1px solid #e0e8f0;border-radius:9px;padding:10px 14px;background:#fff}
.hm-entity>summary{display:flex;align-items:center;gap:10px;font-weight:650}
.hm-entity>summary .prep-small-img{width:40px;height:40px}
.hm-entity-actions{display:flex;gap:8px;margin:12px 0}
.hm-entity form{margin:8px 0}
.hm-inline{display:inline-block;margin-right:8px!important}
.hm-review-switch{display:flex;gap:9px;flex-wrap:wrap;align-items:center;margin:12px 0 14px}
.hm-research-tally{font-size:13px;color:#506b83;margin:-3px 0 16px}
.hm-research-tally strong{color:#183d5a;font-size:14px}
.hm-facebook-box{background:#fff;border:1px solid var(--hm-border);border-radius:10px;margin:10px 0;padding:10px 14px}
.hm-facebook-box>summary{font-size:14px;font-weight:700;color:#234664}
.hm-facebook-box>label{display:block;margin:13px 0 6px;font-weight:650;font-size:13px}
#hm-main .hm-facebook-box textarea{display:block;width:100%;min-height:130px;resize:vertical;font:14px ui-monospace,SFMono-Regular,Consolas,monospace}
.hm-facebook-footer{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;margin:10px 0 3px;font-size:13px;color:#576d80}
.hm-fb-note{font-size:12px;color:#708398;margin:6px 0 0}

.hm-review-switch a[aria-current=page]{box-shadow:0 0 0 2px rgba(55,129,183,.16)}
.hm-status-note{background:#e8f1fa;border-left:4px solid #4487ba;padding:10px 13px;border-radius:6px;margin:10px 0;color:#2a5376}
.hm-status-note.hm-success{background:#e8f6ed;border-color:#45a379;color:#1b6544}
.hm-status-note.hm-warning{background:#fff4e5;border-color:#db9a43;color:#815622}
.hm-compact-help{font-size:13px;color:#6c7d91;margin:4px 0 10px}
.hm-publish-controls{display:flex;flex-wrap:wrap;gap:10px;align-items:center;margin:15px 0}
.hm-location{font-size:12px;color:#637589;overflow-wrap:anywhere}
.hm-publish label{display:grid;gap:5px;margin:10px 0;font-weight:600;font-size:13px}
.hm-publish label:has(input[type=checkbox]){display:flex;align-items:center}
.hm-publish textarea,.hm-publish input[type=url]{width:100%}
.hm-publish .flyer-preview{width:auto;height:auto;max-width:260px;max-height:220px;border-radius:8px}
.hm-work-section .prep-card{padding:12px 14px}
.hm-agent-work .agent-image-grid{display:flex;flex-wrap:wrap}
@media(max-width:1180px){body{grid-template-columns:205px minmax(0,1fr)}#hm-main{padding:22px}}
@media(max-width:800px){body{display:block!important}#hm-global-nav{position:relative;height:auto;overflow:visible;padding:12px 15px}
#hm-global-nav .hm-brand{padding:0 4px 10px}#hm-global-nav .hm-side-kicker{display:none}
#hm-global-nav .hm-nav-links{display:flex;gap:5px;flex-wrap:wrap}
#hm-global-nav a{padding:8px 10px;font-size:13px}#hm-global-nav details{margin-top:5px;padding-top:4px}
#hm-global-nav .hm-local{display:none}#hm-main{padding:18px 14px 65px}
.hm-workbar-form label{flex:1 1 140px}.hm-workbar-form select{min-width:0;width:100%}
.hm-workbar-form input[type=date]{width:100%}.hm-step-heading h1{font-size:25px!important}}
</style>'''

_OLD_NAV = re.compile(r'<nav\b[^>]*>.*?</nav\s*>',re.I|re.S)
_BODY = re.compile(r'<body\b[^>]*>',re.I)
_HEAD_END = re.compile(r'</head\s*>',re.I)
_BODY_END = re.compile(r'</body\s*>',re.I)


MIGRATION_LINKS = frozenset(('/identity','/identity/retired','/metadata/url-groups','/review-events/duplicates','/metadata/matches','/review/queue','/review/duplicates'))

def render(path,workspace_id=None,migration_complete=False):
    wid=str(workspace_id or '')
    if not wid.isdecimal():wid=''
    def link(title,route):
        url=route+('?' + urlencode({'workspace':wid}) if wid and route in WORKSPACE_ROUTES else '')
        active=' aria-current="page"' if path==route else ''
        return '<a href="'+html.escape(url,quote=True)+'"'+active+'>'+html.escape(title)+'</a>'
    main=''.join(link(label,route) for label,route in PRIMARY_LINKS)
    maint=''.join(link(label,route) for label,route in MAINTENANCE_LINKS if not migration_complete or route not in MIGRATION_LINKS)
    return ('<nav id="hm-global-nav" aria-label="Manager navigation">'
            '<div class="hm-brand"><span class="hm-mark">HM</span> HendoMusic Manager</div>'
            '<div class="hm-side-kicker">Weekly workflow</div><div class="hm-nav-links">'+main+'</div>'
            '<details><summary>Settings &amp; maintenance</summary>'
            '<div class="hm-maintenance">'+maint+'</div></details>'
            '<div class="hm-local">Local application</div></nav>')


def add_to_html(page,path,workspace_id=None,migration_complete=False):
    if not _BODY.search(page):return page
    page=_OLD_NAV.sub('',page)
    page=_HEAD_END.sub(lambda m:STYLE+m.group(0),page,count=1)
    page=_BODY_END.sub(lambda m:'</main>'+m.group(0),page,count=1)
    return _BODY.sub(lambda m:m.group(0)+render(path,workspace_id,migration_complete)+'<main id="hm-main">',page,count=1)
