# -*- coding: utf-8 -*-
"""查看摄取任务与问题"""
import sqlite3, os, sys, json
sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(BASE, 'db', 'naturalist.db'))
c.row_factory = sqlite3.Row

print('=== INGEST JOBS ===')
for r in c.execute("SELECT * FROM ingest_jobs ORDER BY id"):
    print(' ', dict(r))

print()
print('=== ISSUES ===')
for r in c.execute("SELECT * FROM ingest_issues ORDER BY id LIMIT 20"):
    d = dict(r)
    d['payload'] = (d.get('payload') or '')[:600]
    print(' ', d)

print()
print('=== MERGE LOG ===')
for r in c.execute("SELECT * FROM merge_log ORDER BY id LIMIT 20"):
    print(' ', dict(r))

print()
print('=== SPECIES KEYS ===')
print(' count =', c.execute("SELECT COUNT(*) FROM species_keys").fetchone()[0])
for r in c.execute("SELECT * FROM species_keys LIMIT 10"):
    print(' ', dict(r))

print()
print('=== PLATE REGIONS ===')
print(' count =', c.execute("SELECT COUNT(*) FROM plate_regions").fetchone()[0])
for r in c.execute("SELECT * FROM plate_regions LIMIT 5"):
    print(' ', dict(r))
c.close()
