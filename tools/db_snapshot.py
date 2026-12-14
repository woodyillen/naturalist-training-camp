"""可靠的数据库快照/恢复（用 sqlite backup API，避免 WAL 不一致）。"""
import sqlite3
import sys
import os

ROOT = r'D:\BaiduSyncdisk\暂存\博物学家'
DB = os.path.join(ROOT, 'db', 'naturalist.db')


def snapshot(dest):
    src = sqlite3.connect(DB)
    dst = sqlite3.connect(dest)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    print(f'快照 -> {dest} ({os.path.getsize(dest)} bytes)')


def restore(src_path):
    src = sqlite3.connect(src_path)
    dst = sqlite3.connect(DB)
    with dst:
        src.backup(dst)
    dst.close()
    src.close()
    print(f'恢复 <- {src_path}')


def check():
    c = sqlite3.connect(DB)
    print('  taxa:', c.execute('select count(*) from taxa').fetchone()[0])
    print('  books:', c.execute('select count(*) from books').fetchone()[0])
    print('  chars:', c.execute('select count(*) from characters').fetchone()[0])
    print('  integrity:', c.execute('PRAGMA integrity_check').fetchone()[0])
    c.close()


if __name__ == '__main__':
    cmd = sys.argv[1]
    if cmd == 'snap':
        snapshot(sys.argv[2])
    elif cmd == 'restore':
        restore(sys.argv[2])
    elif cmd == 'check':
        check()
