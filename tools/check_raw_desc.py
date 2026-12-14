# -*- coding: utf-8 -*-
"""检查 raw_description 填充情况"""
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(BASE, 'db', 'naturalist.db'))
c.row_factory = sqlite3.Row

q = "SELECT COUNT(*) FROM taxa WHERE raw_description IS NOT NULL AND raw_description != ''"
n = c.execute(q).fetchone()[0]
print('taxa with raw_description:', n)

for r in c.execute("SELECT id, name_zh, substr(raw_description,1,160) d FROM taxa "
                    "WHERE raw_description IS NOT NULL AND raw_description != '' LIMIT 4"):
    print(' ', r['id'], r['name_zh'], '|', r['d'])

print()
print('chars with weight/polarity/measurement:')
for k, q in (
    ('weight=3', "SELECT COUNT(*) FROM characters WHERE weight=3"),
    ('weight=1', "SELECT COUNT(*) FROM characters WHERE weight=1"),
    ('negative', "SELECT COUNT(*) FROM characters WHERE polarity='negative'"),
    ('measurable', "SELECT COUNT(*) FROM characters WHERE measurable=1"),
    ('has_measurement', "SELECT COUNT(*) FROM characters WHERE measurement IS NOT NULL AND measurement!=''"),
):
    try:
        print('  %-18s %d' % (k, c.execute(q).fetchone()[0]))
    except Exception as e:
        print('  %-18s ERR %s' % (k, e))
c.close()
