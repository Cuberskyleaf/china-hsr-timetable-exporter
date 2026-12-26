# -*- coding: utf-8 -*-
"""Back up the workspace and archive fixed upstream source revisions."""
import datetime
import hashlib
import json
import pathlib
import shutil
import sqlite3
import zipfile
from contextlib import closing

import requests

ROOT = pathlib.Path(__file__).resolve().parents[1]
RESEARCH = ROOT / '.research' / '2026-10-07'
UPSTREAM = [
    ('RailGoApps/RailGo-Parser', '65129548df7307160eab4c7f77c010bd0e4b69ed'),
    ('tkanng/Train-Crawler', '2d4b8efb4c937a3ffc7bef20e4ae092875a0529a'),
    ('muAluo-Juan/high-speed-railway-network', 'eace61546f014fad18f77e3162b768b01f707b13'),
]


def main():
    RESEARCH.mkdir(parents=True, exist_ok=True)
    backup = RESEARCH / 'backup'
    backup.mkdir(exist_ok=True)
    if not (backup / 'railspider').exists():
        shutil.copytree(ROOT / 'railspider', backup / 'railspider',
                        ignore=shutil.ignore_patterns('__pycache__'))
        for name in ('build_exe.bat', 'requirements.txt', '重新设计方案.md', 'AGENTS.md'):
            shutil.copy2(ROOT / name, backup / name)
        exe = ROOT / 'dist' / '高铁班次采集.exe'
        if exe.exists():
            shutil.copy2(exe, backup / exe.name)
        for name, relative in (('root_database.db', '高铁数据_v2.db'),
                               ('dist_database.db', 'dist/高铁数据_v2.db')):
            source = ROOT / relative
            if source.exists():
                with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as src:
                    with closing(sqlite3.connect(backup / name)) as dst:
                        src.backup(dst)
    manifest = []
    for repo, commit in UPSTREAM:
        name = repo.rsplit('/', 1)[1]
        archive = RESEARCH / (name + '-' + commit[:8] + '.zip')
        url = 'https://codeload.github.com/' + repo + '/zip/' + commit
        if not archive.exists():
            response = requests.get(url, timeout=60)
            response.raise_for_status()
            archive.write_bytes(response.content)
        target = RESEARCH / 'upstream' / name
        if not target.exists():
            target.mkdir(parents=True)
            with zipfile.ZipFile(archive) as bundle:
                for member in bundle.infolist():
                    relative = pathlib.PurePosixPath(member.filename)
                    resolved = (target / pathlib.Path(*relative.parts)).resolve()
                    if not resolved.is_relative_to(target.resolve()):
                        raise ValueError('Unsafe archive path')
                bundle.extractall(target)
        manifest.append({'project': repo, 'commit': commit, 'source_url': url,
                         'archive': archive.name, 'sha256': hashlib.sha256(archive.read_bytes()).hexdigest(),
                         'downloaded_at': datetime.datetime.fromtimestamp(archive.stat().st_mtime,
                             datetime.timezone.utc).isoformat()})
    (RESEARCH / 'manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    print('Backups and three upstream archives ready:', RESEARCH)


if __name__ == '__main__':
    main()
