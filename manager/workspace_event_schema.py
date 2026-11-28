"""Workspace and event schema migration utilities."""
from __future__ import annotations
import sqlite3
from .storage import utc_now

VERSION = 4
STEPS = [
    '''CREATE TABLE IF NOT EXISTS workspaces (
       id INTEGER PRIMARY KEY, start_date TEXT NOT NULL, end_date TEXT NOT NULL,
       timezone TEXT NOT NULL DEFAULT 'America/New_York', created_at_utc TEXT NOT NULL,
       UNIQUE(start_date,end_date,timezone))''',
    '''CREATE TABLE IF NOT EXISTS source_runs (
       id INTEGER PRIMARY KEY, workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
       source_key TEXT NOT NULL, content_sha256 TEXT NOT NULL,
       parser_version TEXT NOT NULL, status TEXT NOT NULL,
       total_observations INTEGER NOT NULL, total_issues INTEGER NOT NULL,
       imported_at_utc TEXT NOT NULL, envelope_path TEXT NOT NULL,
       UNIQUE(workspace_id,source_key,content_sha256,parser_version))''',
    '''CREATE TABLE IF NOT EXISTS source_run_observations (
       source_run_id INTEGER NOT NULL REFERENCES source_runs(id),
       observation_id TEXT NOT NULL REFERENCES observations(id),
       PRIMARY KEY(source_run_id,observation_id))''',
    '''CREATE TABLE IF NOT EXISTS observation_resolutions (
       observation_id TEXT PRIMARY KEY REFERENCES observations(id),
       event_id TEXT REFERENCES events(id) ON DELETE RESTRICT,
       venue_id TEXT REFERENCES venues(id) ON DELETE RESTRICT,
       disposition TEXT NOT NULL CHECK(disposition IN ('linked','needs_review','unparsed')),
       warnings_json TEXT NOT NULL DEFAULT '[]',
       matched_at_utc TEXT NOT NULL)''',
    '''CREATE TABLE IF NOT EXISTS import_issues (
       id INTEGER PRIMARY KEY, source_run_id INTEGER NOT NULL REFERENCES source_runs(id),
       line_number INTEGER NOT NULL, raw_text TEXT NOT NULL, reason TEXT NOT NULL,
       UNIQUE(source_run_id,line_number,raw_text,reason))''',
    '''CREATE TABLE IF NOT EXISTS workspace_events (
       workspace_id INTEGER NOT NULL REFERENCES workspaces(id),
       event_id TEXT NOT NULL REFERENCES events(id),
       review_state TEXT NOT NULL DEFAULT 'imported' CHECK(review_state IN ('imported','needs_review','confirmed','excluded')),
       created_at_utc TEXT NOT NULL,
       PRIMARY KEY(workspace_id,event_id))''',
    '''CREATE TABLE IF NOT EXISTS event_match_suggestions (
       id INTEGER PRIMARY KEY,
       left_event_id TEXT NOT NULL REFERENCES events(id),
       right_event_id TEXT NOT NULL REFERENCES events(id),
       reason TEXT NOT NULL, score INTEGER NOT NULL CHECK(score BETWEEN 0 AND 100),
       status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','same','different','deferred')),
       created_at_utc TEXT NOT NULL, reviewed_at_utc TEXT,
       CHECK(left_event_id < right_event_id),
       UNIQUE(left_event_id,right_event_id))''',
    '''CREATE TABLE IF NOT EXISTS event_match_actions (
       id INTEGER PRIMARY KEY, suggestion_id INTEGER NOT NULL REFERENCES event_match_suggestions(id),
       old_status TEXT NOT NULL,new_status TEXT NOT NULL,
       actor TEXT NOT NULL, changed_at_utc TEXT NOT NULL)''',
    'CREATE INDEX IF NOT EXISTS idx_source_runs_workspace ON source_runs(workspace_id,source_key)',
    'CREATE INDEX IF NOT EXISTS idx_obs_resolution_event ON observation_resolutions(event_id)',
    'CREATE INDEX IF NOT EXISTS idx_workspace_events_status ON workspace_events(workspace_id,review_state)',
    'CREATE INDEX IF NOT EXISTS idx_event_match_queue ON event_match_suggestions(status,score DESC)',
]

def migrate(db: sqlite3.Connection) -> bool:
    version=db.execute('PRAGMA user_version').fetchone()[0]
    if version in (4,5,6,7,8,9,10,11,12,13): return False
    if version!=3: raise RuntimeError(f'Event import requires existing schema 3, found {version}')
    if db.in_transaction: raise RuntimeError('Cannot migrate with a pending transaction')
    db.execute('BEGIN IMMEDIATE')
    try:
        for sql in STEPS: db.execute(sql)
        db.execute('INSERT INTO schema_migrations(version,applied_at_utc,description) VALUES (?,?,?)',
                   (4,utc_now(),'Lossless source runs, workspaces, event observations and reconciliation proposals'))
        db.execute('PRAGMA user_version=4')
        db.commit()
    except Exception:
        db.rollback()
        raise
    return True
