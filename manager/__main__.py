"""HendoMusic Manager command-line interface."""
from __future__ import annotations
import argparse
import json
import sys
import traceback
from pathlib import Path

from .legacy_import import phase1_import
from . import storage
from .canonical import initialize_phase2, phase2_status, mark_suggestion
from .review_web import serve_review
from .event_extension import upgrade as upgrade_events
from .event_import import phase2b_import
from .import_diagnostics import write_diagnostic
from .plugin_runner import list_plugins,setup_plugin,run_plugin
from .quality_audit import quality_scan
from .event_reconciliation import setup as setup_phase2e
from .event_performer_workflow import setup as setup_phase2f
from .catalog_metadata import setup as setup_phase2g
from .media_assets import setup as setup_phase2h
from .legacy_lineup_retirement import setup as setup_phase2i
from .artist_review_workflow import setup as setup_phase2j
from .performer_triage import setup as setup_phase2l
from .static_publisher import export as export_static_site, remember_publication
from .agent_api import setup as setup_agent_api, serve as serve_agent_api
from .install import initialize as initialize_install
from .backup_store import apply_pending as apply_pending_backup


def main() -> int:
    parser=argparse.ArgumentParser(description='HendoMusic Manager')
    sub=parser.add_subparsers(dest='action',required=True)
    for action in ('restore-pending','init-install','import-legacy','init-phase2','status-phase2','serve-phase2','review-match','upgrade-events','import-events','audit-events','list-plugins','setup-plugin','run-plugin','quality-scan','setup-phase2e','setup-phase2f','setup-phase2g','setup-phase2h','setup-phase2i','setup-phase2j','setup-phase2l','publish-site','setup-agent-api','serve-agent-api'):
        subcmd=sub.add_parser(action)
        subcmd.add_argument('--project-root',type=Path,default=Path.cwd(),
                            help='Manager project root (containing manager/ and instance/)' )
        if action=='serve-agent-api':
            subcmd.add_argument('--host',default='127.0.0.1',help='Bind address; use 0.0.0.0 only on trusted LAN with firewall')
            subcmd.add_argument('--port',type=int,default=8766)
        if action=='publish-site':
            subcmd.add_argument('--workspace',type=int,help='Workspace ID, default latest')
            subcmd.add_argument('--output',type=Path,help='Optional new output folder')
        if action=='import-events':
            subcmd.add_argument('--start-date',help='Inclusive YYYY-MM-DD; defaults to staged legacy week-config')
            subcmd.add_argument('--end-date',help='Inclusive YYYY-MM-DD; defaults to staged legacy week-config')
            subcmd.add_argument('--extra-file',type=Path,help='Optional additional plaintext source, e.g. raw Facebook list')
        if action in ('audit-events','quality-scan'):subcmd.add_argument('--workspace',type=int)
        if action=='quality-scan':subcmd.add_argument('--record-suggestions',action='store_true')
        if action in ('setup-plugin','run-plugin'):subcmd.add_argument('--plugin',required=True)
        if action=='run-plugin':
            subcmd.add_argument('--start-date',required=True)
            subcmd.add_argument('--end-date',required=True)
            subcmd.add_argument('--dry-run',action='store_true')
        if action=='serve-phase2':
            subcmd.add_argument('--port',type=int,default=8765)
            subcmd.add_argument('--no-open',action='store_true')
        elif action=='review-match':
            subcmd.add_argument('id',type=int)
            subcmd.add_argument('decision',choices=['same','different','deferred','pending'])
    args=parser.parse_args()
    try:
        if args.action=='restore-pending':
            print(json.dumps(apply_pending_backup(args.project_root),indent=2))
        elif args.action=='init-install':
            print(json.dumps(initialize_install(args.project_root),indent=2))
        elif args.action=='import-legacy':
            info=phase1_import(args.project_root)
            print('\nHendoMusic Manager legacy source import complete')
            print('Files inventoried:',info['file_count'])
            print('New staging CSV rows saved:',info['new_csv_rows_saved'])
            print('New images indexed:',info['new_media_files_indexed'])
            print('Legacy snapshot:',info['archive_path'])
            print('SQLite database:',info['db_path'])
            print('Report:',info['report_path'])
            print('SQLite integrity:',info['db_integrity_check'])
        elif args.action=='init-phase2':
            info=initialize_phase2(args.project_root)
            print('\nHendoMusic Manager catalog initialization complete')
            print('Schema migration applied:',info['migration_applied'])
            print('Canonical artists:',info['current']['counts']['artists'])
            print('Canonical venues:',info['current']['counts']['venues'])
            print('Match suggestions (total):',info['current']['counts']['match_suggestions'])
            print('New suggestions:',info['matching']['new_suggestions'])
            print('SQLite integrity:',info['current']['database_integrity'])
            print('Pre-migration backup:',info['pre_migration_backup'])
            print('Post-migration backup:',info['post_migration_backup'])
            print('Report:',info['report_path'])
            print('\nNo identities were merged. No legacy files were modified.')
        elif args.action=='import-events':
            result=phase2b_import(args.project_root,args.start_date,args.end_date,args.extra_file)
            print('\nEvent import complete')
            print('Schema version:',result['schema_version'])
            print('Workspace:',result['requested_range'])
            print('Import summary:',json.dumps(result['summary'],indent=2))
            print('Database counts:',json.dumps(result['database_counts'],indent=2))
            print('SQLite integrity:',result['integrity'])
            print('Before/after backups:',result['pre_import_backup'],result['post_import_backup'])
            print('Report:',result['report_path'])
        elif args.action=='audit-events':
            result=write_diagnostic(args.project_root,args.workspace)
            print('\nRead-only event audit complete')
            print('Workspace:',result['workspace'])
            print('Events:',result['event_count'],'Review states:',result['workspace_review_states'])
            print('Review reasons:',json.dumps(result['review_reasons'],indent=2))
            print('HTML file:',result['published_html']['file'])
            print('Report:',result['report_path'])
        elif args.action=='quality-scan':
            report=quality_scan(args.project_root,args.workspace,args.record_suggestions)
            print('\nQuality scan:',report['event_count'],'events; suspicious:',len(report['suspect_events']),'duplicate candidates:',len(report['possible_duplicate_pairs']))
            print('Suggestions recorded:',report['suggestions_recorded'],'events flagged:',report['events_flagged'])
            print('Report:',report['report_path'])
            print('Duplicates CSV:',report['duplicates_csv_path'])
        elif args.action=='setup-phase2e':
            print(json.dumps(setup_phase2e(args.project_root),indent=2))
        elif args.action=='setup-phase2f':
            print(json.dumps(setup_phase2f(args.project_root),indent=2))
        elif args.action=='setup-phase2g':
            print(json.dumps(setup_phase2g(args.project_root),indent=2))
        elif args.action=='setup-phase2h':
            print(json.dumps(setup_phase2h(args.project_root),indent=2))
        elif args.action=='setup-phase2i':
            print(json.dumps(setup_phase2i(args.project_root),indent=2))
        elif args.action=='setup-phase2j':
            print(json.dumps(setup_phase2j(args.project_root),indent=2))
        elif args.action=='setup-phase2l':
            print(json.dumps(setup_phase2l(args.project_root),indent=2))
        elif args.action=='setup-agent-api':
            result=setup_agent_api(args.project_root)
            print('Agent API installed:',json.dumps(result,indent=2))
            print('Keep the token file private; never upload it to the webhost.')
        elif args.action=='serve-agent-api':
            if not 1024<=args.port<=65535:raise ValueError('Port must be between 1024 and 65535')
            serve_agent_api(args.project_root,args.host,args.port)
        elif args.action=='publish-site':
            report=export_static_site(args.project_root,args.workspace,args.output)
            if args.output is None:remember_publication(args.project_root,report)
            print('\nStandalone website generated successfully')
            print(json.dumps(report,indent=2))
            print('Open index.html in the output directory for an offline preview.')
        elif args.action=='list-plugins':
            print(json.dumps(list_plugins(args.project_root),indent=2))
        elif args.action=='setup-plugin':
            print(json.dumps(setup_plugin(args.project_root,args.plugin),indent=2))
        elif args.action=='run-plugin':
            print(json.dumps(run_plugin(args.project_root,args.plugin,args.start_date,args.end_date,args.dry_run),indent=2))
        elif args.action=='upgrade-events':
            result=upgrade_events(args.project_root)
            print('\nEvent media / artist links upgrade complete:')
            print(json.dumps(result,indent=2))
        elif args.action=='status-phase2':
            path=args.project_root.resolve()/'instance'/'db'/'hendomusic.sqlite3'
            if not path.is_file():raise FileNotFoundError(f'Not found: {path}')
            with storage.open_database(path) as db:
                result=phase2_status(db)
            print(json.dumps(result,indent=2))
        elif args.action=='serve-phase2':
            if not 1024<=args.port<=65535:raise ValueError('Port must be between 1024 and 65535')
            serve_review(args.project_root,port=args.port,open_browser=not args.no_open)
        elif args.action=='review-match':
            path=args.project_root.resolve()/'instance'/'db'/'hendomusic.sqlite3'
            if not path.is_file():raise FileNotFoundError(f'Not found: {path}')
            with storage.open_database(path) as db:
                print(json.dumps(mark_suggestion(db,args.id,args.decision),indent=2))
        return 0
    except Exception as exc:
        print(f'ERROR: {exc}',file=sys.stderr)
        traceback.print_exc()
        return 1

if __name__=='__main__':raise SystemExit(main())
