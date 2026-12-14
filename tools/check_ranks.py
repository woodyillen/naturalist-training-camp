# -*- coding: utf-8 -*-
"""检查阶元误标"""
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(BASE, 'db', 'naturalist.db'))
c.row_factory = sqlite3.Row

print('rank 分布:')
for r in c.execute('SELECT rank, COUNT(*) n FROM taxa GROUP BY rank ORDER BY n DESC'):
    print('  %-12s %d' % (r['rank'], r['n']))

print()
print('name_zh 以目/科/族结尾但 rank=species:')
rows = c.execute("""SELECT id, name_zh, name_latin FROM taxa
                     WHERE rank='species' AND (
                       name_zh LIKE '%目' OR name_zh LIKE '%科'
                       OR name_zh LIKE '%族')
                     ORDER BY id LIMIT 15""").fetchall()
for r in rows:
    print('  %-6s %-10s %s' % (r['id'], r['name_zh'], r['name_latin']))
print('  合计:', c.execute("""SELECT COUNT(*) FROM taxa WHERE rank='species'
        AND (name_zh LIKE '%目' OR name_zh LIKE '%科' OR name_zh LIKE '%族')""").fetchone()[0])

print()
print('这些误标条目的特征数:')
for r in rows[:8]:
    n = c.execute('SELECT COUNT(*) FROM characters WHERE taxon_id=?',
                  (r['id'],)).fetchone()[0]
    print('  %-6s %-10s chars=%d' % (r['id'], r['name_zh'], n))
c.close()
