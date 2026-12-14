"""跑全部测试套件并汇总结果。"""
import os
import re
import subprocess
import sys

sys.stdout.reconfigure(encoding='utf-8')
ROOT = r'D:\BaiduSyncdisk\暂存\博物学家'

SUITES = [
    'test_parsers.py',
    'test_char_extract.py',
    'test_ingest_engine.py',
    'test_incremental_merge.py',
    'test_multi_book.py',
    'test_e2e.py',
    'check_web.py',
]

env = dict(os.environ)
env['PYTHONIOENCODING'] = 'utf-8'

total_ok = total_no = 0
fails = []
for s in SUITES:
    p = subprocess.run([sys.executable, os.path.join(ROOT, 'tools', s)],
                       capture_output=True, env=env, cwd=ROOT, timeout=300)
    out = (p.stdout + p.stderr).decode('utf-8', 'replace')
    m = re.search(r'通过\s*(\d+)\s*项[，,]\s*失败\s*(\d+)', out)
    if m:
        ok, no = int(m.group(1)), int(m.group(2))
        total_ok += ok
        total_no += no
        status = 'OK ' if no == 0 else 'FAIL'
        print('  [%s] %-26s 通过 %3d，失败 %d' % (status, s, ok, no))
        if no:
            fails.append((s, out))
    else:
        # 没匹配到汇总行 —— 看是否全部通过
        if '全部检查通过' in out:
            print('  [OK ] %-26s 全部检查通过' % s)
        else:
            print('  [?? ] %-26s 未匹配到汇总行 (rc=%d)'
                  % (s, p.returncode))
            fails.append((s, out[-2500:]))

print()
print('合计: 通过 %d，失败 %d' % (total_ok, total_no))
if fails:
    print()
    for s, out in fails:
        print('=== %s ===' % s)
        print(out[-2000:])
