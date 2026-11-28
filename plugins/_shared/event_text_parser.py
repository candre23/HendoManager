"""Legacy plaintext event parser. Produces observations without modifying storage."""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import uuid
from collections import defaultdict

PARSER_VERSION = 'legacy-text-v1.0'
DAYS = r'(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday|Mon|Tue|Tues|Wed|Thu|Thurs|Fri|Sat|Sun)'
DATE_HEADER = re.compile(r'^'+DAYS+r'\s*,?\s+([A-Za-z]+)\s+(\d{1,2})(?:\s*,?\s*(\d{4}))?\s*$',re.I)
MONTHS = {s.lower():i for i,n in enumerate(('January','February','March','April','May','June','July','August','September','October','November','December'),1) for s in (n,n[:3])}
SHOW_HEADING = re.compile(r'^(?:ONE|TWO|THREE|FOUR|FIVE|\d+)\s+SHOWS?!?\s*$',re.I)
TOKEN = r'(?:noon|midnight|(?:[01]?\d|2[0-3])(?::[0-5]\d)?\s*(?:a\.?m\.?|p\.?m\.?)?)'
TIME = re.compile(r'(?<![A-Za-z0-9])('+TOKEN+r')(?![A-Za-z0-9])',re.I)
RANGE = re.compile(r'('+TOKEN+r')\s*(?:-|–|—|\bto\b)\s*('+TOKEN+r'|closing|close|end)',re.I)
DOUBLE = re.compile(r'('+TOKEN+r')\s*(?:&|\band\b)\s*('+TOKEN+r')(?!\s*(?:-|–|—))',re.I)
HEADER_SKIP = re.compile(r'^(?:LOCAL LIVE MUSIC\b|Scraped sources\b|\s*RANGE\b|\s*Source\b|\s*This week\b)',re.I)
GENERIC = re.compile(r'\b(?:open mic|jam session|music bingo|live (?:bluegrass|music)|music at the|songwriter session|no specified artist|tba)\b',re.I)
FESTIVAL = re.compile(r'\b(?:festival|fest\b|fundraiser|fair\b|celebration|parade)\b',re.I)


def iso_date(header, start, end):
    match=DATE_HEADER.match(header.strip())
    if not match:return None
    month=MONTHS.get(match.group(1).lower())
    if not month:return None
    day=int(match.group(2))
    yrs=[int(match.group(3))] if match.group(3) else range(start.year-1,end.year+2)
    matches=[]
    for year in yrs:
        try:
            day_date=dt.date(year,month,day)
            if start<=day_date<=end:matches.append(day_date)
        except ValueError:pass
    if len(matches)==1:return matches[0].isoformat()
    return None


def read_text(raw: bytes) -> str:
    for encoding in ('utf-8-sig','cp1252'):
        try:return raw.decode(encoding)
        except UnicodeDecodeError:continue
    raise ValueError('Unable to decode source file as UTF-8 or Windows-1252')


def _parse_clock(token):
    t=token.strip().lower().replace('.','').replace(' ','')
    if t=='noon':return (12,0,True)
    if t=='midnight':return (0,0,True)
    match=re.fullmatch(r'(\d{1,2})(?::(\d{2}))?(am|pm)?',t)
    if not match:return None
    hr=int(match.group(1));minute=int(match.group(2) or 0);ap=match.group(3)
    if minute>59 or hr>23 or (ap and not 1<=hr<=12):return None
    if ap:hr=(hr%12)+(12 if ap=='pm' else 0)
    return hr,minute,bool(ap or hr>12)


def _start_candidates(token):
    hr,minute,explicit=_parse_clock(token)
    if explicit:return [(hr,minute,False)]
    if hr>12:return [(hr,minute,False)]
    if hr==12:return [(12,minute,True),(0,minute,True)]
    return [(hr+12,minute,True),(hr,minute,True)]


def _single_clock(token):
    candidates=_start_candidates(token)
    if not candidates:return None,False
    for hr,minute,inferred in candidates:
        if 11<=hr<=23:return f'{hr:02d}:{minute:02d}',inferred
    hr,minute,inferred=candidates[0]
    return f'{hr:02d}:{minute:02d}',inferred


def _range_clocks(left,right,daytime_context=False):
    if right.lower().strip() in ('closing','close','end'):
        start,inferred=_single_clock(left)
        return start,None,['end_time_unknown_closing']+(['time_meridiem_inferred'] if inferred else [])
    starts=_start_candidates(left)
    ends=_start_candidates(right)
    if not starts or not ends:return None,None,['unrecognized_time']
    choices=[]
    for sh,sm,si in starts:
        for eh,em,ei in ends:
            start_m=sh*60+sm;end_m=eh*60+em
            if end_m<=start_m:end_m+=1440
            dur=end_m-start_m
            if not 15<=dur<=12*60:continue
            # Prefer plausible gigs of 1–6h, with daytime and evening starts.
            preference=abs(dur-180)/180 + (1.0 if dur>480 else 0)
            if sh<10:preference+=1.1
            if sh==0:preference+=2
            if 10<=sh<14:preference+=.25
            if (sh>=22 and 22<=eh<=23):preference+=.1
            if daytime_context:
                # Brunch / farmers-market performances normally run before
                # evening. Don't reinterpret an explicitly marked PM time.
                if not 8<=sh<=14:preference+=5
                if not 10<=eh<=18:preference+=3
            choices.append((preference,sh,sm,eh,em,si or ei))
    if not choices:
        s,inf=_single_clock(left)
        return s,None,['ambiguous_time_range']+(['time_meridiem_inferred'] if inf else [])
    _,sh,sm,eh,em,inferred=min(choices)
    return f'{sh:02d}:{sm:02d}',f'{eh:02d}:{em:02d}',(['time_meridiem_inferred'] if inferred else [])


def time_slots(text,title=""):
    """Return (slots, warnings) where slots are (start,end,time_text)."""
    source=text.strip()
    warnings=[]
    daytime_context=bool(re.search(r'\b(?:brunch|breakfast|tailgate market|farmers? market|music at the market|morning matinee)\b',title,re.I))
    dual=DOUBLE.search(source)
    # Avoid treating a weekday phrase as a pair of times.
    if dual and not RANGE.search(source):
        starts=[]
        for token in dual.groups():
            v,inf=_single_clock(token)
            if v is None:return [(None,None,source)],['unrecognized_time']
            starts.append((v,None,source))
            if inf:warnings.append('time_meridiem_inferred')
        return starts,sorted(set(warnings))
    matched=RANGE.search(source)
    if matched:
        a,b,w=_range_clocks(*matched.groups(),daytime_context=daytime_context)
        if daytime_context and a and int(a[:2])>=20:
            w.append('daypart_conflict_needs_review')
        return [(a,b,source)],w
    single=TIME.search(source)
    if single:
        a,inf=_single_clock(single.group(1))
        if daytime_context and inf and a and int(a[:2])>=20:
            hr=int(a[:2]);a=f'{(hr-12):02d}'+a[2:]
        flags=['time_meridiem_inferred'] if inf else []
        if daytime_context and a and int(a[:2])>=20:flags.append('daypart_conflict_needs_review')
        return [(a,None,source)],flags
    return [(None,None,source)],['missing_or_unrecognized_time']


_GENRE_WORDS = re.compile(r'\b(?:rock|americana|folk|roots|jazz|country|bluegrass|punk|hardcore|metal|indie|covers?|blues|r&b|music|soul|pop|funk|reggae|experimental)\b',re.I)

def _strip_genre_parenthetical(value):
    """Keep event billing intact, but don't create fake acts from genre notes."""
    m=re.search(r'\s+\(([^()]*)\)\s*$',value)
    if m and _GENRE_WORDS.search(m.group(1)):
        return value[:m.start()].strip()
    return value.strip()

def _split_named_lineup(value):
    """Split explicit guest enumerations; avoid splitting established duos."""
    value=_strip_genre_parenthetical(value)
    if ',' not in value:return [value],False
    parts=[p.strip() for p in value.replace(', and ', ', ').replace(', & ', ', ').split(',') if p.strip()]
    # A final comma-list member may itself contain another unambiguous name.
    if len(parts)>=2 and ' & ' in parts[-1]:
        trailing=[p.strip() for p in parts[-1].split(' & ') if p.strip()]
        if len(trailing)==2:parts=parts[:-1]+trailing
    if len(parts)>=2 and all(1<=len(p.split())<=8 for p in parts):
        return parts,True
    return [value],False


def acts_and_types(title):
    s=title.strip()
    clean=_strip_genre_parenthetical(s)
    hints=[]
    if FESTIVAL.search(s):hints.append('festival')
    if GENERIC.search(s):hints.append('generic')
    if '//' in clean:
        parts=[p.strip() for p in clean.split('//') if p.strip()]
        if len(parts)>1:
            return [{'name':p,'role':'performer'} for p in parts[:24]],sorted(set(hints+['multi_act'])),([] if len(parts)<=24 else ['more_than_24_acts'])
    # Slash-separated underground bills only, not festival phrases like "Oktoberfest / live music by X".
    # Parenthetical genre descriptions (rock / R&B / jazz) are not lineups.
    if clean.count(' / ')>=2 and not FESTIVAL.search(clean):
        parts=[p.strip() for p in clean.split(' / ') if p.strip()]
        if len(parts)>1:return [{'name':p,'role':'performer'} for p in parts[:24]],sorted(set(hints+['multi_act'])),([] if len(parts)<=24 else ['more_than_24_acts'])
    # "w/ special guest" and "w/" can be part of an event title. Extract conservatively.
    guest=re.search(r'\s+(?:w/\s*(?:(?:special\s+guests?|sg)\s*)?|with\s+special\s+guests?\s+|feat\.?\s+|ft\.?\s+)(.+)$',clean,re.I)
    if guest:
        host=clean[:guest.start()].strip(' :-')
        featured=guest.group(1).strip(' :-')
        host_generic=bool(GENERIC.search(host) or re.search(r'(?:session|night|show|series|live at|taps\s*\+\s*tunes|concert|jazz|brunch|music|festival|fest\b)',host,re.I))
        acts=[]
        if host and not host_generic:acts.append({'name':host,'role':'performer'})
        if featured:
            guest_parts,split=_split_named_lineup(featured)
            acts.extend({'name':part,'role':'performer'} for part in guest_parts)
        else:split=False
        return acts,sorted(set(hints+(['multi_act'] if len(acts)>1 else []))),(['guest_billing_needs_review'] if len(acts)>1 else [])+(['lineup_split_needs_review'] if split else [])
    by=re.search(r'\b(?:live\s+music\s+by|music\s+by|live\s+music\s+from)\s+(.+)$',clean,re.I)
    if by:
        performer=by.group(1).strip()
        if performer:
            names,split=_split_named_lineup(performer)
            return [{'name':name,'role':'performer'} for name in names],sorted(set(hints+(['multi_act'] if len(names)>1 else []))),(['lineup_split_needs_review'] if split else [])
    if GENERIC.search(s) or FESTIVAL.search(s):return [],hints,[]
    return [{'name':clean,'role':'performer'}],hints,[]


def _parse_entry(text,active_venue):
    """Return (venue,title,time,group_venue) or None for note/unparsed lines."""
    parts=[p.strip() for p in text.split('*')]
    if len(parts)<2:return None
    if len(parts)>=3 and parts[0] and parts[1] and not SHOW_HEADING.match(parts[1]):
        return parts[0],parts[1],' * '.join(parts[2:]),''
    if len(parts)==2 and SHOW_HEADING.match(parts[1]):
        return parts[0],None,None,parts[0]
    if active_venue and len(parts)>=2 and (TIME.search(parts[0]) or RANGE.search(parts[0])):
        return active_venue,' * '.join(parts[1:]),parts[0],''
    if active_venue and len(parts)==2 and (TIME.search(parts[1]) or RANGE.search(parts[1])):
        # Some Facebook authors write "artist * time", others "time * artist".
        return active_venue,parts[0],parts[1],''
    return None


def parse_legacy_list(text,source_key,start_date,end_date,timezone='America/New_York'):
    """Parse a complete list into standardized observations and explicit issues.

    Dates outside the requested inclusive workspace are excluded, not turned
    into guessed dates. Unexpected material inside a day section is kept as an issue.
    """
    start=dt.date.fromisoformat(start_date);end=dt.date.fromisoformat(end_date)
    if end<start:raise ValueError('End date precedes start date')
    current=None;active_venue='';active_heading='';context=[];observations=[];issues=[];skipped=0
    seen=defaultdict(int)
    lines=text.splitlines()
    for linenum,original in enumerate(lines,1):
        line=original.strip().lstrip('\ufeff')
        if not line or all(x=='*' for x in line):continue
        possible=DATE_HEADER.match(line)
        if possible:
            current=iso_date(line,start,end)
            active_venue='';active_heading='';context=[]
            continue
        if HEADER_SKIP.match(line):continue
        if current is None:
            # Old manual files can contain many sections outside the workspace.
            if _parse_entry(line,'') or ('*' in line and 'SHOWS' in line):
                skipped+=1
            continue
        parsed=_parse_entry(line,active_venue)
        if parsed:
            venue,title,clock,group=parsed
            if group:
                active_venue=group;active_heading=line;context=[]
                continue
            if not title or not clock:
                issues.append({'line_number':linenum,'raw_text':original,'reason':'missing_title_or_time'})
                continue
            if active_venue and venue!=active_venue:
                active_venue='';active_heading='';context=[]
            slots,w=time_slots(clock,title)
            acts,tags,actwarn=acts_and_types(title)
            if not slots:issues.append({'line_number':linenum,'raw_text':original,'reason':'unrecognized_time'});continue
            for slot_index,(start_time,end_time,time_text) in enumerate(slots):
                keytext='\x1f'.join([current,venue.casefold(),title.casefold(),clock.casefold(),str(slot_index)])
                seen[keytext]+=1
                # Identical duplicate rows in one source remain separate observations.
                ident=uuid.uuid5(uuid.UUID('e1d9ae82-d47c-4b87-99d9-7a7a0ac74331'),
                                 source_key+':'+keytext+':'+str(seen[keytext]))
                warnings=sorted(set(w+actwarn))
                observations.append({
                    'source_event_id':str(ident), 'source_url':None,
                    'source_title':title,'source_venue_name':venue,'date':current,
                    'start_time':start_time,'end_time':end_time,
                    'time_text':time_text,'time_precision':'inferred' if 'time_meridiem_inferred' in warnings else ('unknown' if not start_time else 'known'),
                    'timezone':timezone,
                    'event_kind_hint':tags[0] if tags else 'live_music',
                    'advertised_acts':acts,'description':' '.join(context) or None,
                    'event_url':None,'image_url':None,'tags':tags,
                    'raw_text':original,'source_context':{'line_number':linenum,'multi_show_heading':active_heading or None,'preceding_notes':list(context)},
                    'warnings':warnings,
                })
            # Retain the multi-show heading notes for the rest of that group.
            # A new fully qualified venue above already resets this context.
            if not active_venue:context=[]
            continue
        if active_venue:
            # Standalone prose after a multi-show heading belongs to subsequent
            # lines as context, but it's also visible as a parser issue.
            context.append(line)
            issues.append({'line_number':linenum,'raw_text':original,'reason':'multi_show_note_preserved'})
        else:
            issues.append({'line_number':linenum,'raw_text':original,'reason':'unparsed_line'})
    return observations,issues,skipped


def envelope_from_text(raw,source_key,start_date,end_date,timezone='America/New_York'):
    text=read_text(raw)
    observations,issues,skipped=parse_legacy_list(text,source_key,start_date,end_date,timezone)
    return {'schema_version':'1.0','plugin_id':'manager.legacy_text_adapter',
            'plugin_version':PARSER_VERSION,
            'run_id':str(uuid.uuid4()),
            'requested_range':{'start_date':start_date,'end_date':end_date,'end_inclusive':True,'timezone':timezone},
            'status':'success',
            'warnings':[f'{len(issues)} parser issues retained' ] if issues else [],
            'observations':observations},issues,skipped
