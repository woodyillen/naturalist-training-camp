# -*- coding: utf-8 -*-
"""找出引用某个 book_id 的所有表，并清理误建书目"""
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(BASE, 'db', 'naturalist.db'))
c.row_factory = sqlite3.Row

tabs = [r[0] for r in c.execute(
    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
for t in tabs:
    cols = [r[1] for r in c.execute('PRAGMA table_info("%s")' % t)]
    for bc in ('book_id', 'source_id', 'primary_book_id'):
        if bc in cols:
            n = c.execute('SELECT COUNT(*) FROM "%s" WHERE "%s"=2' % (t, bc)).fetchone()[0]
            if n:
                print('%-20s %-18s %d' % (t, bc, n))

print()
print('=== FTS/触发器 ===')
for r in c.execute("SELECT name, tbl_name FROM sqlite_master WHERE type='trigger'"):
    print(' ', r['name'], '->', r['tbl_name'])
c.close()
