"""
博物学家 · 前端静态校验
======================
不依赖浏览器，检查 web/ 下的 HTML / CSS / JS 是否自洽：
  - index.html 引用的资源是否都存在
  - app.js 里用到的 DOM id / class 是否都在 HTML 中定义
  - app.js 调用的 API 路径是否都被 serve.py 实现
  - 括号/引号是否配平（截断检测）

用法:
    python tools/check_web.py
"""
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
TOOLS = os.path.join(ROOT, "tools")

issues = []
warnings = []


def read(p):
    with open(p, "r", encoding="utf-8") as f:
        return f.read()


def main():
    html = read(os.path.join(WEB, "index.html"))
    js = read(os.path.join(WEB, "js", "app.js"))
    css = read(os.path.join(WEB, "css", "app.css"))
    serve = read(os.path.join(TOOLS, "serve.py"))

    # 1) HTML 引用的资源存在
    for m in re.finditer(r'(?:href|src)="([^"]+)"', html):
        ref = m.group(1).split("?")[0]
        if ref.startswith("http") or ref.startswith("#"):
            continue
        full = os.path.normpath(os.path.join(WEB, ref))
        if not os.path.exists(full):
            issues.append(f"HTML 引用了不存在的资源: {ref}")
        else:
            print(f"  [资源 OK] {ref}")

    # 2) JS 用到的 DOM id 必须存在于 HTML
    html_ids = set(re.findall(r'id="([^"]+)"', html))
    js_ids = set(re.findall(r"""\$\(['"]#([A-Za-z0-9_-]+)['"]\)""", js))
    js_ids |= set(re.findall(r"""getElementById\(['"]([A-Za-z0-9_-]+)['"]\)""", js))
    missing = sorted(js_ids - html_ids)
    for i in missing:
        issues.append(f"JS 引用了 HTML 中不存在的 id: #{i}")
    print(f"  [ID] HTML 定义 {len(html_ids)} 个，JS 引用 {len(js_ids)} 个，缺失 {len(missing)}")

    # 3) JS 调用的 API 必须在 serve.py 中实现
    api_calls = set(re.findall(r"""['"](/api/[a-z0-9\-/]*)['"]""", js))
    api_impl = set(re.findall(r'p == "([^"]+)"', serve)) | \
               set(re.findall(r'p\.startswith\("([^"]+)"\)', serve))
    for a in sorted(api_calls):
        base = a.split("?")[0]
        hit = any(base == i or base.startswith(i.rstrip("/")) or i.startswith(base)
                  for i in api_impl)
        if not hit:
            issues.append(f"JS 调用了未实现的 API: {a}")
        else:
            print(f"  [API OK] {a}")

    # 4) JS 里用到的 CSS class 是否在 CSS 中定义（仅提示）
    css_classes = set(re.findall(r'\.([a-zA-Z][\w-]*)', css))
    js_classes = set()
    for m in re.finditer(r'class="([^"$]*)"', js):
        js_classes |= {c for c in m.group(1).split() if c}
    for m in re.finditer(r"""classList\.(?:add|remove|toggle)\(['"]([\w-]+)['"]""", js):
        js_classes.add(m.group(1))
    undef = sorted(c for c in js_classes if c not in css_classes)
    if undef:
        warnings.append(f"JS 用到但 CSS 未定义的 class: {', '.join(undef)}")

    # 5) 括号配平（检测被截断的文件）
    for name, src in (("app.js", js), ("app.css", css), ("index.html", html)):
        for op, cl in (("{", "}"), ("(", ")"), ("[", "]")):
            if src.count(op) != src.count(cl):
                issues.append(f"{name} 括号不配平: {op}={src.count(op)} {cl}={src.count(cl)}")
        print(f"  [括号] {name}: {{}}={src.count('{')}/{src.count('}')} "
              f"()={src.count('(')}/{src.count(')')} []={src.count('[')}/{src.count(']')}")

    # 6) 关键函数是否都有定义
    for fn in ("loadTaxa", "selectTaxon", "loadQuiz", "answer", "switchView",
               "renderGrowth", "assetUrl", "api", "apiPost",
               "setupUpload", "scanFolder", "loadBooks", "loadTasks"):
        if f"function {fn}" not in js and f"{fn} = " not in js:
            issues.append(f"JS 缺少函数定义: {fn}")
        else:
            print(f"  [函数] {fn} 已定义")

    # 7) serve.py 的路由与前端调用对齐
    for route in ("/api/stats", "/api/taxa", "/api/quiz", "/api/user",
                  "/api/answer", "/api/ingest/books", "/api/ingest/tasks",
                  "/api/ingest/scan", "/api/ingest/start",
                  "/api/ingest/upload"):
        if route not in serve:
            issues.append(f"serve.py 缺少路由: {route}")

    # 8) 入库模块存在且可导入
    it_path = os.path.join(TOOLS, "ingest_tasks.py")
    if not os.path.exists(it_path):
        issues.append("缺少 tools/ingest_tasks.py")
    else:
        sys.path.insert(0, TOOLS)
        try:
            import ingest_tasks
            for fn in ("start_task", "save_upload", "guess_title"):
                if not hasattr(ingest_tasks, fn):
                    issues.append(f"ingest_tasks 缺少函数: {fn}")
            # 关键：文件名清洗不能有路径穿越
            bad = ingest_tasks.safe_filename("../../evil.pdf")
            if ".." in bad or "/" in bad:
                issues.append(f"safe_filename 未阻止路径穿越: {bad}")
            else:
                print(f"  [安全] 文件名清洗正常: {bad}")
        except Exception as e:
            issues.append(f"ingest_tasks 导入失败: {e}")

    print("\n" + "=" * 56)
    if warnings:
        print("提示（不影响运行）：")
        for w in warnings:
            print(f"  ⚠ {w}")
    if issues:
        print(f"发现 {len(issues)} 个问题：")
        for i in issues:
            print(f"  ✗ {i}")
        return 1
    print("✓ 全部检查通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
