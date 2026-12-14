"""博物学家 桌面启动器（打包为 exe 的入口）。

打包版与源码版共用同一套 tools/serve.py 后端：
  - 网页前端内嵌在 exe 中（只读资源）；
  - 图鉴库（题库数据库）与标本图片放在 exe 同级的「图鉴库」文件夹，
    由本启动器定位后交给后端；
  - 用户进度、上传文件等可写数据放在 exe 同级的 data/ 目录。

用法:
    python tools/launcher.py --port 8848 [--browser] [--library PATH]

默认弹出桌面窗口（WebView）；加 --browser 则在浏览器中打开。
"""
import argparse
import os
import sys
import threading
import time
import webbrowser

FROZEN = bool(getattr(sys, "frozen", False))


def bundle_root():
    """只读资源根目录（exe 解包临时目录 / 源码根目录）。"""
    if FROZEN:
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def app_root():
    """可写数据根目录（exe 所在目录 / 源码根目录）。"""
    if FROZEN:
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def find_library(explicit=None):
    """定位图鉴库文件夹（内含 db/naturalist.db）。

    优先级：--library 参数 > 环境变量 > exe 同级「图鉴库」> 程序目录。
    """
    candidates = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("NATURALIST_LIBRARY"):
        candidates.append(os.environ["NATURALIST_LIBRARY"])
    candidates.append(os.path.join(app_root(), "图鉴库"))
    candidates.append(app_root())

    for base in candidates:
        if os.path.exists(os.path.join(base, "db", "naturalist.db")):
            return base
    return None


def prepare_data_dir():
    """准备可写数据目录（进度、上传、任务状态）。"""
    data = os.path.join(app_root(), "data")
    os.makedirs(os.path.join(data, "db"), exist_ok=True)
    os.makedirs(os.path.join(data, "work", "uploads"), exist_ok=True)
    return data


def _run_ingest_worker(argv):
    """冻结模式下由 exe 自身充当入库子进程（--ingest-worker）。

    打包后 sys.executable 是 exe 本身，不能用 `python -u script.py` 方式
    拉子进程（exe 不认识 -u 与脚本路径，会直接报 unrecognized arguments）。
    这里以本 exe 为解释器、--ingest-worker 为哨兵重新进入同一程序执行入库。
    """
    sys.path.insert(0, os.path.join(bundle_root(), "tools"))
    sys.path.insert(0, os.path.join(bundle_root(), "db"))
    # 窗口版 exe 无控制台时 sys.stdout/stderr 为 None：尽量接回继承的标准句柄
    # （父进程以 PIPE 捕获进度/统计时靠这个通道回传输出），接不上才落 devnull。
    for _name, _fd in (("stdout", 1), ("stderr", 2)):
        if getattr(sys, _name, None) is None:
            try:
                setattr(sys, _name, os.fdopen(_fd, "w", encoding="utf-8", closefd=False))
            except Exception:
                try:
                    setattr(sys, _name, open(os.devnull, "w", encoding="utf-8"))
                except Exception:
                    pass
    # 子命令：ingest（新引擎，默认）/ legacy（旧 process_book，仅回溯对照）
    sub = argv[0] if argv else "ingest"
    rest = argv[1:] if argv else []
    if sub == "legacy":
        import process_book
        return process_book.main(rest)
    import ingest_engine
    return ingest_engine.main(rest)


def main():
    # 入库子进程哨兵：必须在 argparse 之前拦截，否则会被当成启动参数报错
    if "--ingest-worker" in sys.argv:
        i = sys.argv.index("--ingest-worker")
        data = prepare_data_dir()
        os.environ.setdefault("NATURALIST_DATA", data)
        os.environ.setdefault("NATURALIST_ASSETS", app_root())
        os.environ.setdefault("NATURALIST_LIBRARY", app_root())
        lib = find_library(os.environ.get("NATURALIST_LIBRARY"))
        if lib:
            os.environ["NATURALIST_LIBRARY"] = lib
            os.environ["NATURALIST_ASSETS"] = lib
        # 窗口模式 exe 无控制台：错误双写到日志文件，便于定位
        _logp = os.path.join(data, "worker.log")
        try:
            with open(_logp, "a", encoding="utf-8") as f:
                f.write("worker argv=%r frozen=%s meipass=%s\n"
                        % (sys.argv[i + 1:], FROZEN,
                           getattr(sys, "_MEIPASS", "")))
                f.flush()
        except Exception:
            pass
        try:
            code = _run_ingest_worker(sys.argv[i + 1:])
        except Exception:
            import traceback
            traceback.print_exc()
            try:
                with open(_logp, "a", encoding="utf-8") as f:
                    f.write(traceback.format_exc())
            except Exception:
                pass
            code = 1
        sys.exit(code or 0)
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8848)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--browser", action="store_true",
                    help="在系统浏览器中打开，而不是弹出桌面窗口")
    ap.add_argument("--library", help="图鉴库文件夹路径（含 db/naturalist.db）")
    args = ap.parse_args()

    library = find_library(args.library)
    if not library:
        print("找不到图鉴库：请把「图鉴库」文件夹放在程序同级目录，")
        print("或用 --library 指定（文件夹内需有 db/naturalist.db）。")
        sys.exit(1)
    print(f"图鉴库: {library}")

    data = prepare_data_dir()
    os.environ["NATURALIST_DATA"] = data
    # 图鉴库与标本图片都在图鉴库文件夹内
    os.environ["NATURALIST_ASSETS"] = library
    # 后端读取图鉴库数据库时也指向该文件夹
    os.environ["NATURALIST_LIBRARY"] = library

    sys.path.insert(0, os.path.join(bundle_root(), "tools"))
    sys.path.insert(0, os.path.join(bundle_root(), "db"))

    import serve

    url = f"http://{args.host}:{args.port}"

    if args.browser:
        def _open():
            time.sleep(1.5)
            webbrowser.open(url)
        threading.Thread(target=_open, daemon=True).start()

        sys.argv = ["serve.py", "--port", str(args.port), "--host", args.host,
                    "--force"]
        serve.main()
        return

    # 默认：后台起本地服务，前台弹桌面窗口
    def _serve():
        sys.argv = ["serve.py", "--port", str(args.port), "--host", args.host,
                    "--force"]
        try:
            serve.main()
        except Exception as e:  # 端口被占用等
            print("本地服务启动失败:", e)

    threading.Thread(target=_serve, daemon=True).start()

    # 等服务就绪后再打开窗口
    import urllib.request
    for _ in range(60):
        try:
            urllib.request.urlopen(url + "/api/stats", timeout=1)
            break
        except Exception:
            time.sleep(0.5)

    import webview
    webview.create_window("博物学家训练营", url,
                          width=1280, height=860, min_size=(960, 640))
    webview.start()


if __name__ == "__main__":
    main()
