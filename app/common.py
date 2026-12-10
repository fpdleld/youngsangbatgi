"""여러 창에서 같이 쓰는 도우미."""
import os
import subprocess
import sys
import tempfile

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW

LOGIN_BROWSERS = {"크롬": "chrome", "웨일": "whale", "엣지": "edge", "파이어폭스": "firefox"}


def resource_dir():
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def find_tool(name):
    exe = name + (".exe" if IS_WIN else "")
    for p in (os.path.join(resource_dir(), "bin", exe), os.path.join(resource_dir(), "bin", name, exe)):
        if os.path.isfile(p):
            return p
    for d in os.environ.get("PATH", "").split(os.pathsep) + ["/opt/homebrew/bin", "/usr/local/bin"]:
        c = os.path.join(d, exe)
        if d and os.path.isfile(c):
            return c
    return None


def self_command():
    """yt-dlp 를 맡길 자기 자신 실행 명령."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--ytdlp"]
    return [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "youngsangbatgi.py"), "--ytdlp"]


def base_ytdlp_args():
    a = []
    ff = find_tool("ffmpeg")
    if ff:
        a += ["--ffmpeg-location", os.path.dirname(ff)]
    deno = find_tool("deno")
    if deno:
        a += ["--js-runtimes", "deno:" + deno]
    return a


def login_args(login, method, cookie_file):
    if not login:
        return []
    if method == "cookies.txt 파일" and cookie_file:
        return ["--cookies", cookie_file]
    if method in LOGIN_BROWSERS:
        return ["--cookies-from-browser", LOGIN_BROWSERS[method]]
    return []


def run_ytdlp_capture(args, timeout=180):
    """yt-dlp 를 따로 실행해서 (stdout 내용, 로그 내용, 종료코드) 를 돌려줌."""
    tmp = tempfile.mkdtemp(prefix="ysb-q-")
    out, log = os.path.join(tmp, "out.txt"), os.path.join(tmp, "log.txt")
    env = dict(os.environ, YSB_OUT=out, YSB_LOG=log, PYTHONIOENCODING="utf-8")
    try:
        p = subprocess.run(self_command() + args, env=env, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=timeout, creationflags=NO_WINDOW)
        code = p.returncode
    except subprocess.TimeoutExpired:
        code = -1
    read = lambda f: open(f, encoding="utf-8", errors="replace").read() if os.path.exists(f) else ""
    return read(out), read(log), code


def fmt_time(sec, ms=True):
    sec = max(0.0, float(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if ms:
        return "%d:%02d:%06.3f" % (h, m, s)
    return "%d:%02d:%02d" % (h, m, int(s))
