"""Read-only legacy filesystem scanning and lossless import orchestration.

Only storage.py opens the SQLite database. No originals are modified.
"""
from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import json
import os
import shutil
import tempfile
import zipfile
from collections import Counter
from pathlib import Path

from . import storage

IMAGE_EXTENSIONS={'.jpg','.jpeg','.png','.webp','.avif','.gif','.bmp','.tif','.tiff'}
CSV_NAMES=('artists.csv','venues.csv')


def sha256_file(path: Path) -> str:
    h=hashlib.sha256()
    with path.open('rb') as fh:
        for chunk in iter(lambda:fh.read(1024*1024),b''): h.update(chunk)
    return h.hexdigest()


def scan_source(root: Path) -> list[dict]:
    if not root.is_dir(): raise ValueError(f'Legacy directory does not exist: {root}')
    files=[]
    for p in sorted(root.rglob('*'),key=lambda p:p.relative_to(root).as_posix().casefold()):
        if p.is_symlink(): raise ValueError(f'Symlinks are not supported in this read-only legacy snapshot: {p}')
        if not p.is_file(): continue
        rel=p.relative_to(root).as_posix()
        ext=p.suffix.lower()
        kind='csv' if rel.casefold() in CSV_NAMES else ('media' if ext in IMAGE_EXTENSIONS else ('text' if ext=='.txt' else 'other'))
        before=p.stat()
        digest=sha256_file(p)
        after=p.stat()
        if before.st_size!=after.st_size or before.st_mtime_ns!=after.st_mtime_ns:
            raise RuntimeError(f'File changed while hashing: {rel}. Close running legacy applications and retry.')
        files.append({'rel':rel,'path':p,'sha256':digest,'size':before.st_size,'kind':kind,'extension':ext})
    if not files: raise ValueError('Legacy directory contains no files')
    paths={f['rel'].casefold() for f in files}
    for csv_name in CSV_NAMES:
        if csv_name not in paths: raise ValueError(f'Missing mandatory legacy source: {csv_name}')
    return files


def decode_csv(raw: bytes) -> tuple[str,str]:
    for encoding in ('utf-8-sig','cp1252'):
        try: return raw.decode(encoding),encoding
        except UnicodeDecodeError: pass
    raise ValueError('Unable to decode legacy CSV')


def parse_csv(raw: bytes) -> tuple[str,list[tuple[int,int,int,str,int,int]],dict]:
    text, encoding=decode_csv(raw)
    reader=csv.reader(io.StringIO(text,newline=''), strict=True)
    parsed=[]
    header=None
    previous_line=0
    repeated=0
    field_mismatches=0
    for ordinal,row in enumerate(reader, start=1):
        first_line=previous_line+1
        last_line=reader.line_num
        previous_line=last_line
        if ordinal == 1: header=[v.lstrip('\ufeff').strip() for v in row]
        normalized=[v.lstrip('\ufeff').strip() for v in row]
        repeat=int(ordinal>1 and normalized==header)
        repeated+=repeat
        if len(row)!=len(header): field_mismatches+=1
        parsed.append((ordinal,first_line,last_line,json.dumps(row,ensure_ascii=False),int(ordinal==1),repeat))
    if not header: raise ValueError('CSV is missing header')
    return encoding,parsed,{'rows_total':len(parsed),'data_rows':len(parsed)-1,'repeated_header_rows':repeated,'field_count_mismatches':field_mismatches,'header':header,'encoding':encoding}


def verify_archive(path: Path, files: list[dict]) -> None:
    """Check both ZIP checksums and exact byte equality to the scanned source manifest."""
    with zipfile.ZipFile(path) as z:
        if set(z.namelist()) != {f['rel'] for f in files}:
            raise RuntimeError('Snapshot does not have the expected files')
        for f in files:
            digest = hashlib.sha256()
            with z.open(f['rel']) as entry:
                for chunk in iter(lambda: entry.read(1024*1024), b''):
                    digest.update(chunk)
            if digest.hexdigest() != f['sha256']:
                raise RuntimeError(f'Snapshot content differs from scanned source: {f["rel"]}')


def create_archive(root: Path, files: list[dict], outdir: Path, manifest_sha: str) -> tuple[Path,bool]:
    outdir.mkdir(parents=True,exist_ok=True)
    name=f'legacy_snapshot_{manifest_sha[:20]}.zip'
    dest=outdir/name
    if dest.exists():
        verify_archive(dest,files)
        return dest,False
    fd,temp=tempfile.mkstemp(prefix='.snapshot_',suffix='.tmp',dir=outdir)
    os.close(fd)
    try:
        with zipfile.ZipFile(temp,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=2,allowZip64=True) as z:
            for f in files:
                z.write(f['path'],arcname=f['rel'])
        verify_archive(Path(temp),files)
        # Check inputs did not change between original scan and archive creation.
        for f in files:
            if sha256_file(f['path']) != f['sha256']:
                raise RuntimeError(f'Source changed during snapshot creation: {f["rel"]}')
        os.replace(temp,dest)
        return dest,True
    finally:
        if os.path.exists(temp): os.unlink(temp)


def phase1_import(project_root: Path, *, snapshot: bool=True) -> dict:
    project_root=project_root.resolve()
    legacy=(project_root/'OldSiteData').resolve()
    instance=project_root/'instance'
    # Prevent DB, backup, report and the eventual application from being placed inside legacy tree.
    if instance==legacy or legacy in instance.parents:raise ValueError('Instance directory cannot be inside OldSiteData')
    files=scan_source(legacy)
    manifest_sha=hashlib.sha256(json.dumps([(f['rel'],f['sha256'],f['size']) for f in files],separators=(',',':')).encode()).hexdigest()
    archive,created=create_archive(legacy,files,instance/'backups',manifest_sha)

    dbpath=instance/'db'/'hendomusic.sqlite3'
    db=storage.open_database(dbpath)
    source_counts={}
    try:
        storage.initialize_schema(db)
        storage.integrity_check(db)
        imported_sources=0
        reused_sources=0
        imported_rows=0
        new_media=0
        counts=Counter(f['kind'] for f in files)
        # All staging writes occur in one transaction; failed imports leave no partial batch.
        with db:
            for f in files:
                if f['kind'] in ('csv','text'):
                    raw=f['path'].read_bytes()
                    if hashlib.sha256(raw).hexdigest()!=f['sha256']:
                        raise RuntimeError(f'Source changed while importing: {f["rel"]}')
                    kind=f['kind']
                    if kind=='csv':
                        enc,rows,metrics=parse_csv(raw)
                        source_counts[f['rel']]=metrics
                    else:
                        enc=None # original text bytes are stored exactly; encoding is not presumed
                        rows=[]
                    sid,is_new=storage.insert_source(db,f['rel'],kind,raw,f['sha256'],enc)
                    if is_new:
                        imported_sources+=1
                        if rows: storage.insert_csv_rows(db,sid,rows); imported_rows+=len(rows)
                    else: reused_sources+=1
                elif f['kind']=='media':
                    new_media+=storage.insert_media(db,f['rel'],f['sha256'],f['size'],f['extension'])
            summary={'phase':'legacy_staging_v1',
                     'created_at_utc':storage.utc_now(),
                     'source_root':str(legacy),'db_path':str(dbpath),
                     'archive_path':str(archive),'new_archive_created':created,
                     'manifest_sha256':manifest_sha,
                     'file_count':len(files),'files_by_kind':dict(counts),
                     'imported_sources':imported_sources,'reused_sources':reused_sources,
                     'new_csv_rows_saved':imported_rows,
                     'new_media_files_indexed':new_media,
                     'csv':source_counts,
                     'scope':'Legacy staging only: no canonical artist/venue/event matches, no website publication.'}
            batch=storage.insert_batch(db,legacy,len(files),manifest_sha,archive,json.dumps(summary,ensure_ascii=False,sort_keys=True),
                                       [(f['rel'],f['sha256'],f['kind']) for f in files])
            summary['import_batch_id']=batch
        storage.integrity_check(db)
        # Consistent on-line backup, never a raw copy of a live WAL-mode database.
        db_backup=instance/'backups'/f'hendomusic_db_after_batch_{batch:04d}.sqlite3'
        storage.backup_database(db,db_backup)
        summary['database_backup_path']=str(db_backup)
        summary['db_integrity_check']='ok'
    finally: db.close()

    reportdir=instance/'reports'
    reportdir.mkdir(parents=True,exist_ok=True)
    reportpath=reportdir/f'phase1_import_batch_{batch:04d}.json'
    reportpath.write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    summary['report_path']=str(reportpath)
    return summary
