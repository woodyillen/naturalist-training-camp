"""
博物学家 · 端到端功能测试
========================
覆盖：统计 -> 列表 -> 搜索 -> 详情 -> 出题 -> 作答 -> 成长 -> 对比

用法:
    python tools/test_e2e.py
"""
import os
import sys
import json
import uuid
import urllib.request
import urllib.parse

BASE = "http://127.0.0.1:8848"
PASS, FAIL = 0, 0


def check(label, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✓ {label}" + (f"  ({detail})" if detail else ""))
    else:
        FAIL += 1
        print(f"  ✗ {label}  {detail}")


def get(path, params=None):
    if params:
        path += "?" + urllib.parse.urlencode(params)
    r = urllib.request.urlopen(BASE + path, timeout=20)
    return json.loads(r.read().decode("utf-8")), r.status


def post(path, body):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    r = urllib.request.urlopen(req, timeout=20)
    return json.loads(r.read().decode("utf-8"))


def raw(path):
    r = urllib.request.urlopen(BASE + path, timeout=20)
    return r.status, r.headers.get("Content-Type"), len(r.read())


def main():
    print("\n【1】统计")
    st, _ = get("/api/stats")
    check("物种数 > 0", st["species"] > 0, f"{st['species']} 种")
    check("属数 > 0", st["genera"] > 0, f"{st['genera']} 属")
    check("图片数 > 0", st["images"] > 0, f"{st['images']} 图")
    check("图版数 > 0", st["plates"] > 0, f"{st['plates']} 版")

    print("\n【2】物种列表")
    lst, _ = get("/api/taxa", {"rank": "species", "limit": 10})
    check("返回 10 条", len(lst["items"]) == 10, f"实得 {len(lst['items'])}")
    check("含中文名", all(i["name_zh"] for i in lst["items"]))
    check("含拉丁名", all(i["name_latin"] for i in lst["items"]))
    check("拉丁名为双名法",
          all(" " in i["name_latin"] for i in lst["items"]),
          ", ".join(i["name_latin"] for i in lst["items"][:3]))
    check("含图片路径", sum(1 for i in lst["items"] if i.get("image")) > 0)

    print("\n【3】检索")
    cn, _ = get("/api/taxa", {"q": "夜蛾", "limit": 5})
    check("中文检索有结果", cn["count"] > 0, f"{cn['count']} 条")
    check("结果均为中文名",
          all(any("一" <= ch <= "鿿" for ch in i["name_zh"]) for i in cn["items"]))
    la, _ = get("/api/taxa", {"q": "Acleris", "limit": 5})
    check("拉丁检索有结果", la["count"] > 0, f"{la['count']} 条")

    print("\n【4】物种详情")
    tid = lst["items"][0]["id"]
    d, _ = get(f"/api/taxon/{tid}")
    check("返回物种", d["id"] == tid, d["name_zh"])
    check("含图片列表", isinstance(d.get("images"), list))
    check("含同属其他种", isinstance(d.get("siblings"), list))
    check("含识别特征字段", isinstance(d.get("characters"), list))

    print("\n【5】图片资源")
    if lst["items"][0].get("image"):
        p = "/assets/" + lst["items"][0]["image"].replace("assets/", "")
        code, ctype, size = raw(p)
        check("图片可访问", code == 200, f"{code} {ctype} {size}B")
        check("是 JPEG", "jpeg" in (ctype or ""))
        check("体积合理", size > 10000, f"{size}B")
    else:
        check("图片可访问", False, "无图片路径")

    print("\n【6】出题")
    q, _ = get("/api/quiz")
    check("有题干", bool(q.get("stem")), q.get("stem", ""))
    check("4 个选项", len(q["options"]) == 4)
    check("恰好 1 个正确答案", sum(1 for o in q["options"] if o["correct"]) == 1)
    check("选项带中文名", all("（" in o["text"] for o in q["options"]))
    check("含标本图", bool(q.get("image")), q.get("image", ""))
    # source 约定：正确项为 "correct"，干扰项为 same_genus / random
    check("干扰项来源已标注",
          all(o.get("source") in ("correct", "same_genus", "random")
              for o in q["options"]))
    print(f"       干扰项构成: {q.get('distractor_mix')}")

    print("\n【7】作答与游戏化")
    right = [o for o in q["options"] if o["correct"]][0]
    wrong = [o for o in q["options"] if not o["correct"]][0]

    # 用唯一用户名，保证每次运行的计数从零开始
    # （用户进度持久化在 db/progress.db，固定名会累积历史导致断言失真）
    tester = "测试员_%s" % uuid.uuid4().hex[:8]

    r1 = post("/api/answer", {"name": tester, "chosen": right["taxon_id"],
                               "correct_taxon": right["taxon_id"]})
    check("答对判定正确", r1["correct"] is True)
    check("XP 增加", r1["xp"] >= 10, f"{r1['xp']} XP")
    check("连击 +1", r1["streak"] == 1, f"streak={r1['streak']}")
    check("返回完整用户状态",
          r1.get("user", {}).get("total_answered") == 1,
          f"answered={r1.get('user', {}).get('total_answered')}")
    check("已掌握计数正确", r1["user"]["mastered"] >= 1)

    r2 = post("/api/answer", {"name": tester, "chosen": wrong["taxon_id"],
                               "correct_taxon": right["taxon_id"]})
    check("答错判定正确", r2["correct"] is False)
    check("答错连击归零", r2["streak"] == 0)
    check("答错仍有正反馈 XP", r2["xp"] > r1["xp"], f"{r2['xp']} XP")
    check("错误计数累积", r2["wrong_count"] >= 1)

    u, _ = get("/api/user", {"name": tester})
    check("正确率已计算", u["accuracy"] is not None, f"{u['accuracy']}%")
    check("已作答计数为 2", u["total_answered"] == 2, f"answered={u['total_answered']}")
    check("等级已提升", u["level"] >= 1, f"Lv.{u['level']} {u['title']}")

    print("\n【8】网页资源")
    for path, label in (("/", "首页"), ("/js/app.js", "前端脚本"),
                        ("/css/app.css", "样式表")):
        code, ctype, size = raw(path)
        check(f"{label}可访问", code == 200, f"{code} {size}B")

    print("\n" + "=" * 56)
    print(f"通过 {PASS} 项，失败 {FAIL} 项")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
