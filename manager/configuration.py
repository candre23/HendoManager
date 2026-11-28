"""Installation-level settings; local overrides never belong in a release archive."""
from __future__ import annotations
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULTS_FILE=Path(__file__).resolve().parent.parent/'config'/'manager-defaults.json'


def defaults():
    return json.loads(DEFAULTS_FILE.read_text(encoding='utf-8-sig'))


def load(root):
    settings=defaults()
    target=Path(root)/'instance/config/manager.json'
    if target.is_file():
        if target.stat().st_size>64000:raise ValueError('Manager configuration is too large')
        custom=json.loads(target.read_text(encoding='utf-8-sig'))
        if not isinstance(custom,dict) or any(k not in settings for k in custom):raise ValueError('Unknown Manager configuration setting')
        settings.update(custom)
    zone=settings['timezone']
    if not isinstance(zone,str) or not zone or len(zone)>100:raise ValueError('Invalid timezone')
    # Existing Windows installations may lack the optional IANA tzdata package.
    # No new dependency is required for the historical default.
    try:ZoneInfo(zone)
    except ZoneInfoNotFoundError:
        if zone!='America/New_York':raise ValueError('Unknown timezone or missing IANA timezone data; install tzdata') from None
    for k,lo,hi in [('week_start_weekday',0,6),('default_range_days',1,36)]:
        v=settings[k]
        if type(v) is not int or not lo<=v<=hi:raise ValueError(f'Invalid {k}: expected {lo} through {hi}')
    for k in ('venue_place_suffixes','legacy_image_hosts','legacy_image_path_prefixes','additional_generic_website_hosts'):
        v=settings[k]
        if not isinstance(v,list) or any(not isinstance(x,str) or not x.strip() or len(x)>200 for x in v):raise ValueError('Invalid '+k)
    return settings


def local_today(settings):
    try:return dt.datetime.now(ZoneInfo(settings['timezone'])).date()
    except ZoneInfoNotFoundError:return dt.date.today()


def default_range(settings):
    today=local_today(settings)
    start=today-dt.timedelta(days=(today.weekday()-settings['week_start_weekday'])%7)
    return start.isoformat(),(start+dt.timedelta(days=settings['default_range_days']-1)).isoformat()
