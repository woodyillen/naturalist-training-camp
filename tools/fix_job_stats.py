"""修正被 dry-run 污染的 job 记录：按真实 merge_log 重算合并命中数。"""
import sqlite3
import json
import os

ROOT = r'D:\BaiduSyncdisk\暂存\博物学家'
DB = os.path.join(ROOT, 'db', 'naturalist.db')

c = sqlite3.connect(DB)
c.row_factory = sqlite3.Row

for job in c.execute("SELECT * FROM ingest_jobs").fetchall():
    jid = job['id']
    # 该 job 实际合并到的不同物种数
    hits = c.execute(
        """SELECT COUNT(DISTINCT target_taxon_id) FROM merge_log
           WHERE job_id=? AND action='merged' AND target_taxon_id IS NOT NULL""",
        (jid,)).fetchone()[0]
    merged = c.execute(
        """SELECT COUNT(*) FROM merge_log
           WHERE job_id=? AND action='merged'""", (jid,)).fetchone()[0]
    created = c.execute(
        """SELECT COUNT(*) FROM merge_log
           WHERE job_id=? AND action='created'""", (jid,)).fetchone()[0]
    chars = c.execute(
        """SELECT COUNT(*) FROM character_sources WHERE book_id=?
           AND book_id IS NOT NULL""", (job['id'],)).fetchone()[0]

    old_msg = job['message']
    new_msg = "摄取完成：新增 %d 种，合并命中 %d 种" % (created, hits)
    c.execute(
        """UPDATE ingest_jobs SET taxa_new=?, taxa_merged=?, taxa_updated=?,
               message=? WHERE id=?""",
        (created, merged, hits, new_msg, jid))
    print(f'  job#{jid} {job["title"]}')
    print(f'    旧: {old_msg}')
    print(f'    新: {new_msg}  (合并事件 {merged} / 不同物种 {hits})')

c.commit()
print()
print('=== 修正后 ===')
for r in c.execute("SELECT id, title, status, pages_done, taxa_new, taxa_merged, taxa_updated, message FROM ingest_jobs"):
    print(' ', dict(r))
c.close()
