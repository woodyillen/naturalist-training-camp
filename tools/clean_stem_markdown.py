# -*- coding: utf-8 -*-
"""清理题库里残留的 Markdown 强调标记。

起因：反向辨识题的题干写成了 "以下哪项**不**属于 XX？"，
这是 Markdown 语法；但前端用 textContent 渲染，
`**` 会原样显示给用户。

处理：把题干里的 `**xx**` 还原成纯文本。
只改 stem，不动选项与答案。
"""
import os
import re
import sys
import sqlite3

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB = os.path.join(ROOT, "db", "naturalist.db")

MD_BOLD = re.compile(r"\*\*(.+?)\*\*")


def main():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, qtype, stem FROM questions WHERE stem LIKE '%**%'"
    ).fetchall()
    print("题干含 ** 的题目: %d" % len(rows))

    changed = []
    for r in rows:
        new = MD_BOLD.sub(r"\1", r["stem"])
        if new != r["stem"]:
            conn.execute(
                "UPDATE questions SET stem=? WHERE id=?", (new, r["id"]))
            changed.append((r["id"], r["qtype"], r["stem"], new))

    conn.commit()
    print("已修正: %d" % len(changed))
    for c in changed[:5]:
        print("   id=%s [%s]\n     旧: %s\n     新: %s" % c)

    # 复查
    left = conn.execute(
        "SELECT COUNT(*) FROM questions WHERE stem LIKE '%**%'").fetchone()[0]
    print("复查：剩余含 ** 的题目 %d 条" % left)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
