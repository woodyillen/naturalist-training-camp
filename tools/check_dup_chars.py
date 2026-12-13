# -*- coding: utf-8 -*-
"""检查并清理重复特征"""
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(BASE, 'db', 'naturalist.db'))
c.row_factory = sqlite3.Row

rows = c.execute("""SELECT taxon_id, char_text, COUNT(*) n FROM characters
                    GROUP BY taxon_id, char_text HAVING COUNT(*)>1""").fetchall()
print('重复特征组数:', len(rows))
total_dup = sum(r['n'] - 1 for r in rows)
print('多余行数:', total_dup)

if rows:
    for r in rows[:8]:
        keep = c.execute(
            """SELECT id, verified, weight FROM characters
               WHERE taxon_id=? AND char_text=?
               ORDER BY verified DESC, weight DESC, id ASC LIMIT 1""",
            (r['taxon_id'], r['char_text'])).fetchone()
        ids = [x['id'] for x in c.execute(
            """SELECT id FROM characters WHERE taxon_id=? AND char_text=?
               ORDER BY verified DESC, weight DESC, id ASC""",
            (r['taxon_id'], r['char_text']))]
        print('  taxon=%s text=%r n=%d keep=%s drop=%s'
              % (r['taxon_id'], r['char_text'][:30], r['n'],
                 keep['id'], ids[1:]))
c.close()
