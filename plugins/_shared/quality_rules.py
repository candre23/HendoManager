"""Conservative, transparent eligibility checks for scraper observations.

Only obvious non-performances and calendar headings are excluded, and every
excluded source line is preserved as an import issue. Rules are deliberately
small and source-specific, not an attempt to classify music with an LLM.
"""
from __future__ import annotations
import re

WEEKDAY = r'(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)'
MONTH = r'(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)'
DATE_HEADING = re.compile(rf'^(?:{WEEKDAY}\s*,?\s+)?{MONTH}\s+\d{{1,2}}(?:st|nd|rd|th)?(?:\s*,?\s+\d{{4}})?\s*!?$',re.I)
MUSIC = re.compile(r'\b(?:live music|performance|concert|band|singer|acoustic|bluegrass|jazz|folk|rock|musician|jam session|open mic|dj)\b',re.I)
# Avoid broad rules like "festival" or "brunch"; both frequently include music.
NON_MUSIC = (
    ('trivia', re.compile(r'^(?:themed\s+)?(?:music\s+)?trivia\s*(?:night|nights)?\s*!?$',re.I)),
    ('karaoke', re.compile(r'^.*\b(?:themed\s+)?karaoke(?:\s+(?:night|nights))?\s*!?$',re.I)),
    ('televised_sports', re.compile(r'^nfl\s+sundays?\s*!?$',re.I)),
    ('wine_dinner', re.compile(r'^(?:holiday\s+)?wine\s+dinner\s*!?$',re.I)),
    ('beer_release', re.compile(r'^.+\b(?:ipa|beer|lager|ale)\b.{0,85}\brelease\b.*$',re.I)),
)

def eligibility(title,plugin_id,config=None):
    """Return (action,reason), where action in keep / exclude / review."""
    title=' '.join(str(title or '').split()).strip(' :-')
    if not title:return 'exclude','empty_event_title'
    if DATE_HEADING.fullmatch(title):return 'exclude','calendar_date_heading_not_event'
    # These exclusions are opt-in source rules, not global assumptions.
    if (config or {}).get('exclude_non_music',False):
        for reason,pattern in NON_MUSIC:
            if pattern.fullmatch(title):
                if reason=='karaoke' and bool((config or {}).get('include_karaoke')):return 'keep',''
                return 'exclude','non_music_'+reason
    return 'keep',''


def apply_rules(envelope,issues,plugin_id,config=None):
    retained=[];excluded=[]
    for obs in envelope['observations']:
        decision,reason=eligibility(obs.get('source_title',''),plugin_id,config)
        if decision=='exclude':
            excluded.append({'title':obs.get('source_title',''),'reason':reason,
                             'line_number':obs.get('source_context',{}).get('line_number',0) or 0})
            issues.append({'line_number':obs.get('source_context',{}).get('line_number',0) or 0,
                           'raw_text':obs.get('raw_text',''), 'reason':reason})
        else:retained.append(obs)
    envelope['observations']=retained
    envelope['quality_exclusions']=excluded
    if excluded:envelope.setdefault('warnings',[]).append(f'{len(excluded)} non-event or date-heading rows quarantined (view Parser issues)')
    return excluded
