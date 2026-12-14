# -*- coding: utf-8 -*-
"""调查重复学名的来源"""
import sqlite3, os, sys
sys.stdout.reconfigure(encoding='utf-8')

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
c = sqlite3.connect(os.path.join(BASE, 'db', 'naturalist.db'))
c.row_factory = sqlite3.Row

print('=== 重复学名样例 ===')
rows = c.execute("""SELECT name_latin, COUNT(*) n, GROUP_CONCAT(id) ids,
                     GROUP_CONCAT(COALESCE(name_zh,'-')) zhs
                    FROM taxa WHERE name_latin IS NOT NULL AND name_latin<>''
                    GROUP BY name_latin HAVING COUNT(*)>1 ORDER BY n DESC LIMIT 8""").fetchall()
for r in rows:
    print('  %-34s n=%d ids=%s zh=%s' % (r['name_latin'], r['n'], r['ids'], r['zhs']))

print()
print('=== 重复项的 rank 分布 ===')
rows = c.execute("""SELECT t.rank, COUNT(*) FROM taxa t JOIN (
                      SELECT name_latin FROM taxa
                       WHERE name_latin IS NOT NULL AND name_latin<>''
                       GROUP BY name_latin HAVING COUNT(*)>1) d
                    ON t.name_latin=d.name_latin GROUP BY t.rank""").fetchall()
for r in rows:
    print(' ', r[0], r[1])

print()
print('=== 重复项是否有 characters / images ===')
for r in c.execute("""SELECT id, name_zh, name_latin, rank FROM taxa
                      WHERE name_latin IN (
                        SELECT name_latin FROM taxa WHERE name_latin IS NOT NULL
                         AND name_latin<>'' GROUP BY name_latin HAVING COUNT(*)>1)
                      ORDER BY name_latin, id LIMIT 10"""):
    nc = c.execute("SELECT COUNT(*) FROM characters WHERE taxon_id=?", (r['id'],)).fetchone()[0]
    ni = c.execute("SELECT COUNT(*) FROM images WHERE taxon_id=?", (r['id'],)).fetchone()[0]
    ns = c.execute("SELECT COUNT(*) FROM taxon_sources WHERE taxon_id=?", (r['id'],)).fetchone()[0]
    print('  id=%-5s %-8s %-28s rank=%-8s chars=%d imgs=%d srcs=%d'
          % (r['id'], r['name_zh'] or '-', r['name_latin'], r['rank'], nc, ni, ns))

print()
print('=== species_keys 覆盖 ===')
print('species_keys:', c.execute("SELECT COUNT(*) FROM species_keys").fetchone()[0])
print('distinct latin in taxa:', c.execute(
    "SELECT COUNT(DISTINCT name_latin) FROM taxa WHERE name_latin IS NOT NULL AND name_latin<>''").fetchone()[0])
c.close()
