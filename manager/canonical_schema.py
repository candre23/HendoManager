"""Manager-owned schema migration 2: canonical entities and reversible match review.

Only executed through Manager Core, never by a plugin. Uses a single SQLite
transaction for DDL and migration metadata, with a consistent preflight backup.
"""
from __future__ import annotations

import sqlite3
from .storage import utc_now

SCHEMA_VERSION = 2

STEPS = [
    '''CREATE TABLE IF NOT EXISTS artists (
       id TEXT PRIMARY KEY,
       legacy_row_id INTEGER NOT NULL UNIQUE REFERENCES legacy_csv_rows(id) ON DELETE RESTRICT,
       original_name TEXT NOT NULL,
       display_name TEXT NOT NULL DEFAULT '',
       website_url TEXT NOT NULL DEFAULT '',
       image_url TEXT NOT NULL DEFAULT '',
       style_text TEXT NOT NULL DEFAULT '',
       kind_hint TEXT NOT NULL CHECK(kind_hint IN ('likely_artist','possible_event','multi_act','generic','unknown')),
       research_status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(research_status IN
           ('unreviewed','confirmed','no_reliable_information_found','not_applicable','intentionally_skipped')),
       created_at_utc TEXT NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS idx_artists_name ON artists(original_name COLLATE NOCASE)',
    'CREATE INDEX IF NOT EXISTS idx_artists_kind ON artists(kind_hint)',
    '''CREATE TABLE IF NOT EXISTS artist_aliases (
       id INTEGER PRIMARY KEY,
       artist_id TEXT NOT NULL REFERENCES artists(id) ON DELETE RESTRICT,
       alias_text TEXT NOT NULL,
       normalized_text TEXT NOT NULL,
       review_status TEXT NOT NULL CHECK(review_status IN ('legacy_unverified','confirmed','rejected')),
       origin TEXT NOT NULL,
       UNIQUE(artist_id, normalized_text)
    )''',
    'CREATE INDEX IF NOT EXISTS idx_artist_alias_key ON artist_aliases(normalized_text)',
    '''CREATE TABLE IF NOT EXISTS venues (
       id TEXT PRIMARY KEY,
       legacy_row_id INTEGER NOT NULL UNIQUE REFERENCES legacy_csv_rows(id) ON DELETE RESTRICT,
       source_name TEXT NOT NULL,
       display_name TEXT NOT NULL,
       website_url TEXT NOT NULL DEFAULT '',
       maps_url TEXT NOT NULL DEFAULT '',
       town TEXT NOT NULL DEFAULT '',
       image_url TEXT NOT NULL DEFAULT '',
       research_status TEXT NOT NULL DEFAULT 'unreviewed' CHECK(research_status IN
           ('unreviewed','confirmed','no_reliable_information_found','not_applicable','intentionally_skipped')),
       created_at_utc TEXT NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS idx_venues_source ON venues(source_name COLLATE NOCASE)',
    '''CREATE TABLE IF NOT EXISTS venue_aliases (
       id INTEGER PRIMARY KEY,
       venue_id TEXT NOT NULL REFERENCES venues(id) ON DELETE RESTRICT,
       alias_text TEXT NOT NULL,
       normalized_text TEXT NOT NULL,
       review_status TEXT NOT NULL CHECK(review_status IN ('legacy_unverified','confirmed','rejected')),
       origin TEXT NOT NULL,
       UNIQUE(venue_id, normalized_text)
    )''',
    'CREATE INDEX IF NOT EXISTS idx_venue_alias_key ON venue_aliases(normalized_text)',
    '''CREATE TABLE IF NOT EXISTS match_suggestions (
       id INTEGER PRIMARY KEY,
       entity_type TEXT NOT NULL CHECK(entity_type IN ('artist','venue')),
       left_id TEXT NOT NULL,
       right_id TEXT NOT NULL,
       reason TEXT NOT NULL CHECK(reason IN ('exact_name','shared_url','fuzzy_name')),
       score INTEGER NOT NULL CHECK(score BETWEEN 0 AND 100),
       evidence_json TEXT NOT NULL,
       status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','same','different','deferred')),
       created_at_utc TEXT NOT NULL,
       reviewed_at_utc TEXT,
       UNIQUE(entity_type,left_id,right_id)
    )''',
    'CREATE INDEX IF NOT EXISTS idx_match_suggestions_queue ON match_suggestions(status,score DESC,id)',
    '''CREATE TABLE IF NOT EXISTS match_review_actions (
       id INTEGER PRIMARY KEY,
       suggestion_id INTEGER NOT NULL REFERENCES match_suggestions(id) ON DELETE RESTRICT,
       old_status TEXT NOT NULL,
       new_status TEXT NOT NULL,
       reviewer TEXT NOT NULL,
       created_at_utc TEXT NOT NULL
    )''',
    '''CREATE TABLE IF NOT EXISTS events (
       id TEXT PRIMARY KEY,
       title TEXT NOT NULL,
       event_date TEXT NOT NULL,
       venue_id TEXT REFERENCES venues(id) ON DELETE RESTRICT,
       advertised_venue TEXT,
       start_time TEXT,
       end_time TEXT,
       event_type_json TEXT NOT NULL DEFAULT '[]',
       description TEXT,
       research_status TEXT NOT NULL DEFAULT 'unreviewed',
       created_at_utc TEXT NOT NULL
    )''',
    'CREATE INDEX IF NOT EXISTS idx_events_date ON events(event_date,venue_id)',
    '''CREATE TABLE IF NOT EXISTS event_acts (
       id TEXT PRIMARY KEY,
       event_id TEXT NOT NULL REFERENCES events(id) ON DELETE RESTRICT,
       position INTEGER NOT NULL,
       advertised_name TEXT NOT NULL,
       artist_id TEXT REFERENCES artists(id) ON DELETE RESTRICT,
       UNIQUE(event_id,position)
    )''',
    '''CREATE TABLE IF NOT EXISTS observations (
       id TEXT PRIMARY KEY,
       source_key TEXT NOT NULL,
       source_record_key TEXT,
       payload_json TEXT NOT NULL,
       observed_at_utc TEXT NOT NULL
    )''',
    '''CREATE TABLE IF NOT EXISTS event_observations (
       event_id TEXT NOT NULL REFERENCES events(id) ON DELETE RESTRICT,
       observation_id TEXT NOT NULL REFERENCES observations(id) ON DELETE RESTRICT,
       PRIMARY KEY(event_id,observation_id)
    )''',
]


def apply_migration(db: sqlite3.Connection) -> bool:
    current = db.execute('PRAGMA user_version').fetchone()[0]
    if SCHEMA_VERSION <= current <= 12:
        return False
    if current != 1:
        raise RuntimeError(f'Phase 2 requires the existing Phase 1 database (schema 1); found schema {current}.')
    if db.in_transaction:
        raise RuntimeError('Schema migration requires no pending transaction.')
    db.execute('BEGIN IMMEDIATE')
    try:
        for sql in STEPS:
            db.execute(sql)
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES (?,?,?)',
                   (2, utc_now(), 'Canonical artist/venue staging, match suggestions, event-first table foundations'))
        db.execute('PRAGMA user_version=2')
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True
