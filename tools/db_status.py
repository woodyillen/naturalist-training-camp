# -*- coding: utf-8 -*-
"""数据库状态检查"""
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(BASE, 'db', 'naturalist.db')

c = sqlite3.connect(DB)
tabs = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
print('TABLES:', tabs)
for t in tabs:
    try:
        n = c.execute('SELECT COUNT(*) FROM "%s"' % t).fetchone()[0]
        print('  %-24s %d' % (t, n))
    except Exception as e:
        print('  %-24s ERR %s' % (t, e))

print()
print('BOOKS:')
for r in c.execute("SELECT id, slug, title, page_count, status FROM books"):
    print('  ', r)

print()
print('RANK COUNTS:')
for r in c.execute("SELECT rank, COUNT(*) FROM taxa GROUP BY rank"):
    print('  ', r)

print()
print('SAMPLE SPECIES:')
for r in c.execute("SELECT id, name_zh, name_latin, authority FROM taxa WHERE rank='species' ORDER BY id LIMIT 12"):
    print('  ', r)

print()
print('LAYOUT ROWS:', c.execute("SELECT COUNT(*) FROM books_layout").fetchone()[0])
print('SYNONYMS:', c.execute("SELECT COUNT(*) FROM synonyms").fetchone()[0])
print('LATIN ALIASES:', c.execute("SELECT COUNT(*) FROM latin_aliases").fetchone()[0])
print('CONFUSABLE PAIRS:', c.execute("SELECT COUNT(*) FROM confusable_pairs").fetchone()[0])
print('QUESTIONS:', c.execute("SELECT COUNT(*) FROM questions").fetchone()[0])
c.close()
