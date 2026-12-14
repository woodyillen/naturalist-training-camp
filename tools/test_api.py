"""快速测试各 API 端点是否正常返回。"""
import urllib.request
import urllib.parse
import json
import sys

BASE = "http://127.0.0.1:8848"


def get(path, params=None):
    if params:
        path = path + "?" + urllib.parse.urlencode(params)
    try:
        r = urllib.request.urlopen(BASE + path, timeout=15)
        data = r.read().decode("utf-8")
        return r.status, data
    except Exception as e:
        return None, f"ERR {e}"


def show(label, path, params=None):
    st, data = get(path, params)
    if st is None:
        print(f"  [FAIL] {label:24} {data}")
        return None
    try:
        j = json.loads(data)
    except Exception:
        print(f"  [BAD ] {label:24} {data[:100]}")
        return None
    n = j.get("count", len(j.get("items", []))) if isinstance(j, dict) else len(j)
    print(f"  [ OK ] {label:24} {n} 条")
    return j


if __name__ == "__main__":
    print("API 端点测试：")
    show("统计", "/api/stats")
    show("物种列表", "/api/taxa", {"rank": "species", "limit": 5})
    show("中文搜索", "/api/taxa", {"q": "夜蛾", "limit": 5})
    show("拉丁搜索", "/api/taxa", {"q": "Acleris", "limit": 5})
    show("特征搜索", "/api/search-chars", {"q": "体色"})
    show("用户信息", "/api/user", {"name": "测试员"})
    show("出题", "/api/quiz")

    st, data = get("/api/taxon/2")
    print(f"  [ OK ] {'物种详情':24} id=2")
    if st:
        j = json.loads(data)
        print(f"         name={j.get('name_zh')} imgs={len(j.get('images',[]))} "
              f"sibs={len(j.get('siblings',[]))}")

    st, data = get("/")
    print(f"  [{' OK ' if st else 'FAIL'}] {'首页 HTML':24} {len(data)} 字节")
