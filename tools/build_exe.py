"""一键打包为 exe（Windows）。

用法（在项目根目录）:
    python tools/build_exe.py [输出目录]

输出目录默认为 打包/；例如输出到「输出」文件夹：
    python tools/build_exe.py "D:/.../博物学家/输出"

产物:
    打包/博物学家训练营.exe         单文件可执行程序（不含图鉴数据）
    打包/图鉴库/                    题库数据库与标本图片（可单独分发/更新）
    打包/README-运行说明.txt        使用说明

说明:
  - 网页前端（web/）打进 exe；
  - 图鉴库（题库数据库 db/naturalist.db 与标本图片 assets/）放在
    exe 同级的「图鉴库」文件夹，不内嵌，exe 因此更小；
  - 首次运行会在 exe 旁生成 data/（训练进度、上传文件）。
"""
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "打包")
sys.path.insert(0, os.path.join(ROOT, "tools"))
import version as VER
NAME = VER.APP_NAME
EXE_NAME = f"{NAME}_v{VER.VERSION}"   # 带版本号的文件名


def main():
    # 输出目录：可用命令行参数指定，默认 打包/
    global OUT
    if len(sys.argv) > 1:
        OUT = os.path.abspath(sys.argv[1])
    os.makedirs(OUT, exist_ok=True)
    launcher = os.path.join(ROOT, "tools", "launcher.py")
    sep = os.pathsep  # Windows 上是 ;

    add_data = [
        (os.path.join(ROOT, "web"), "web"),
        (os.path.join(ROOT, "db", "dao.py"), "db"),
        (os.path.join(ROOT, "db", "schema.sql"), "db"),
        (os.path.join(ROOT, "db", "taxonomy_skeleton.json"), "db"),
        (os.path.join(ROOT, "tools", "ingest_tasks.py"), "tools"),
        (os.path.join(ROOT, "tools", "ingest_engine.py"), "tools"),
        (os.path.join(ROOT, "tools", "ocr_engine.py"), "tools"),
        (os.path.join(ROOT, "tools", "parse_entries.py"), "tools"),
        (os.path.join(ROOT, "tools", "parse_description.py"), "tools"),
        (os.path.join(ROOT, "tools", "split_latin.py"), "tools"),
        (os.path.join(ROOT, "tools", "plate_split.py"), "tools"),
        (os.path.join(ROOT, "tools", "process_book.py"), "tools"),
        (os.path.join(ROOT, "tools", "version.py"), "tools"),
    ]

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onefile", "--windowed",
        "--name", EXE_NAME,
        "--distpath", OUT,
        "--workpath", os.path.join(ROOT, "work", "pyi_build"),
        "--specpath", os.path.join(ROOT, "work", "pyi_build"),
        "--collect-submodules", "rapidocr_onnxruntime",
        "--collect-data", "rapidocr_onnxruntime",
        "--hidden-import", "pymupdf",
        "--hidden-import", "PIL",
        "--hidden-import", "numpy",
        "--hidden-import", "dao",
        "--hidden-import", "ingest_engine",
        "--hidden-import", "process_book",
        "--hidden-import", "ingest_tasks",
        "--hidden-import", "version",
        "--hidden-import", "webview",
        "--hidden-import", "webview.platforms.winforms",
        "--collect-data", "webview",
    ]
    for src, dst in add_data:
        cmd += ["--add-data", f"{src}{sep}{dst}"]
    cmd.append(launcher)

    print("运行:", " ".join(cmd))
    subprocess.check_call(cmd, cwd=ROOT)

    # 附带：图鉴库（数据库 + 标本图片）与运行说明
    lib = os.path.join(OUT, "图鉴库")
    os.makedirs(os.path.join(lib, "db"), exist_ok=True)

    def _sync(src, dst):
        if not os.path.exists(src):
            return
        if os.path.isdir(src):
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)

    print("同步图鉴库（数据库 + 标本图片，体积较大，可能较慢）…")
    _sync(os.path.join(ROOT, "db", "naturalist.db"),
          os.path.join(lib, "db", "naturalist.db"))
    _sync(os.path.join(ROOT, "assets"), os.path.join(lib, "assets"))

    guide = os.path.join(OUT, "README-运行说明.txt")
    with open(guide, "w", encoding="utf-8") as f:
        f.write(
            f"博物学家训练营 · 专业图鉴识别训练系统\n"
            f"版本：v{VER.VERSION}（{VER.RELEASE_NOTE}）\n"
            f"{'=' * 32}\n\n"
            f"1. 双击「{EXE_NAME}.exe」启动，直接弹出软件窗口。\n"
            f"2. 同级的「图鉴库」文件夹存放题库与标本图片，请勿移动或删除；\n"
            f"   更新图鉴时只需替换其中的 db/naturalist.db 与 assets/。\n"
            f"3. 首次运行会在 exe 旁生成 data/ 目录（训练进度、上传文件）。\n"
            f"4. 关闭：直接关闭窗口即可。\n"
            f"5. 换端口：{EXE_NAME}.exe --port 9000\n"
            f"6. 用浏览器打开：{EXE_NAME}.exe --browser\n"
            f"7. 自定义图鉴库位置：{EXE_NAME}.exe --library D:\\我的图鉴库\n")
    print("打包完成:", os.path.join(OUT, EXE_NAME + ".exe"))


if __name__ == "__main__":
    main()
