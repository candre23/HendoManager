"""Non-destructive candidate scoring for event reconciliation.

A fuzzy venue identity is NEVER grounds for an automatic merge. At most it
produces a review suggestion. Human decisions remain authoritative.
"""
from __future__ import annotations
import difflib
import re
from .canonical import normalize_name
from . import configuration

PLACE_ENDINGS=set(configuration.defaults()['venue_place_suffixes'])
VENUE_GENERIC={'the','co','company','inc','llc'}
TITLE_GENERIC={'the','live','music','show','concert','performance'}
GENRE=re.compile(r'\b(?:rock|americana|folk|roots|jazz|country|bluegrass|punk|hardcore|metal|indie|covers?|blues|r&b|r and b|soul|reggae|music|funk)\b',re.I)

def venue_key(s,place_suffixes=None):
    name=normalize_name(s).replace(' brewing company',' brewing').replace(' brewing co',' brewing')
    name=name.replace(' brewery',' brewing')
    for place in sorted(PLACE_ENDINGS if place_suffixes is None else {normalize_name(p) for p in place_suffixes},key=len,reverse=True):
        if name.endswith(' '+place):name=name[:-(len(place)+1)]
    terms=[t for t in name.split() if t not in VENUE_GENERIC]
    return ' '.join(terms)

def event_key(s,venue='',place_suffixes=None):
    s=s or ''
    # Remove a parenthetical ONLY when it looks like a genre or description.
    match=re.search(r'\s+\(([^()]*)\)\s*$',s)
    if match and GENRE.search(match.group(1)):s=s[:match.start()]
    name=normalize_name(s)
    ven=venue_key(venue,place_suffixes)
    if ven and name.startswith(ven+' '):name=name[len(ven)+1:]
    if name.endswith(' show'):name=name[:-5]
    if name.startswith('live music with '):name=name[16:]
    if name.startswith('live music w '):name=name[13:]
    return ' '.join(name.split())

def venue_score(a,b,place_suffixes=None):
    ka,kb=venue_key(a,place_suffixes),venue_key(b,place_suffixes)
    if not ka or not kb:return 0.0
    if ka==kb:return 1.0
    ta=set(ka.split());tb=set(kb.split())
    inter=ta&tb
    # Require two distinctive words; don't propose every "Main Street" venue.
    if len(inter)<2:return 0.0
    ratio=difflib.SequenceMatcher(None,ka,kb).ratio()
    overlap=len(inter)/max(len(ta),len(tb))
    if (ka.startswith(kb+' ') or kb.startswith(ka+' ')) and overlap>=.55:
        return max(ratio,0.86)
    if ratio>=.75 and overlap>=.57:return max(ratio,overlap)
    return 0.0

def title_score(a,b,venue_a='',venue_b='',place_suffixes=None):
    ka,kb=event_key(a,venue_a,place_suffixes),event_key(b,venue_b,place_suffixes)
    if not ka or not kb:return 0.0
    if ka==kb:return 1.0
    if ka.removeprefix('the ')==kb.removeprefix('the '):return .98
    return difflib.SequenceMatcher(None,ka,kb).ratio()

def same_time_close(a,b,minutes=0):
    if not a or not b:return False
    try:
        diff=abs((int(a[:2])*60+int(a[3:]))-(int(b[:2])*60+int(b[3:])))
        return diff<=minutes
    except (ValueError,IndexError):return False

START_TOLERANCE_MINUTES = 15

def _minutes(value):
    if not isinstance(value,str) or not re.fullmatch(r'\d{2}:\d{2}',value):return None
    h,m=map(int,value.split(':'))
    return h*60+m if h<24 and m<60 else None

def _interval(start,end):
    first,last=_minutes(start),_minutes(end)
    if first is None:return None,None
    if last is not None:
        if last<first:last+=24*60 # overnight on the advertised date
        elif last==first:last=None # zero-length is not a known duration
    return first,last

def time_conflict(a,b):
    """Known ranges must intersect; unknown ends are start points, not guessed durations."""
    sa,ea=_interval(a.get('start_time'),a.get('end_time'))
    sb,eb=_interval(b.get('start_time'),b.get('end_time'))
    if sa is None or sb is None:return False
    if ea is not None and eb is not None:
        return max(sa,sb)<min(ea,eb) # touching endpoints are not overlaps
    if ea is None and eb is None:return abs(sa-sb)<=START_TOLERANCE_MINUTES
    if ea is None:sa,sb,ea,eb=sb,sa,eb,ea
    return sa-START_TOLERANCE_MINUTES<=sb<ea

def same_venue(a,b):
    va,vb=a.get('venue_id'),b.get('venue_id')
    if va and vb:return va==vb
    # Exact normalized advertised names are review evidence when an ID is missing.
    na=normalize_name(a.get('advertised_venue') or '')
    nb=normalize_name(b.get('advertised_venue') or '')
    return bool(na and na==nb)

def candidate_pair(a,b,*,place_suffixes=None):
    """Input event dicts; return confidence+reason or None.

    Does not determine that events ARE identical. This is only review ranking.
    """
    if a.get('id')==b.get('id') or a.get('event_date')!=b.get('event_date'):
        return None
    conflict=same_venue(a,b) and time_conflict(a,b)
    if not same_time_close(a.get('start_time'),b.get('start_time'),15):
        return (65,'same_venue_time_overlap') if conflict else None
    va=a.get('advertised_venue') or '';vb=b.get('advertised_venue') or ''
    vs=venue_score(va,vb,place_suffixes)
    if vs<.76 and not (a.get('venue_id') and a.get('venue_id')==b.get('venue_id')):return None
    ts=title_score(a.get('title',''),b.get('title',''),va,vb,place_suffixes)
    if ts<.75:return (65,'same_venue_time_overlap') if conflict else None
    if not same_time_close(a.get('start_time'),b.get('start_time'),0) and ts<.95:
        return (65,'same_venue_time_overlap') if conflict else None
    score=round(100*(.40*max(vs,1 if a.get('venue_id') and a.get('venue_id')==b.get('venue_id') else vs)+.60*ts))
    reason='same_venue_similar_billing' if a.get('venue_id') and a.get('venue_id')==b.get('venue_id') else 'possible_venue_alias_duplicate'
    return score,reason
