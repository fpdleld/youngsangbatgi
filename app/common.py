"""여러 창에서 같이 쓰는 도우미."""
import os
import subprocess
import sys
import tempfile

IS_MAC = sys.platform == "darwin"
IS_WIN = sys.platform.startswith("win")
NO_WINDOW = 0x08000000 if IS_WIN else 0  # CREATE_NO_WINDOW

AUTO_LOGIN = "자동 찾기"
LOGIN_BROWSERS = {"크롬": "chrome", "웨일": "whale", "엣지": "edge", "브레이브": "brave",
                  "파이어폭스": "firefox", "사파리": "safari"}


def _browser_roots():
    h = os.path.expanduser("~")
    if IS_MAC:
        sup = os.path.join(h, "Library", "Application Support")
        return {"chrome": [os.path.join(sup, "Google", "Chrome")],
                "whale": [os.path.join(sup, "Naver", "Whale")],
                "edge": [os.path.join(sup, "Microsoft Edge")],
                "brave": [os.path.join(sup, "BraveSoftware", "Brave-Browser")],
                "firefox": [os.path.join(sup, "Firefox", "Profiles")],
                "safari": [os.path.join(h, "Library", "Containers", "com.apple.Safari", "Data", "Library", "Cookies"),
                           os.path.join(h, "Library", "Cookies")]}
    if IS_WIN:
        la = os.environ.get("LOCALAPPDATA", os.path.join(h, "AppData", "Local"))
        ra = os.environ.get("APPDATA", os.path.join(h, "AppData", "Roaming"))
        return {"chrome": [os.path.join(la, "Google", "Chrome", "User Data")],
                "whale": [os.path.join(la, "Naver", "Naver Whale", "User Data")],
                "edge": [os.path.join(la, "Microsoft", "Edge", "User Data")],
                "brave": [os.path.join(la, "BraveSoftware", "Brave-Browser", "User Data")],
                "firefox": [os.path.join(ra, "Mozilla", "Firefox", "Profiles")]}
    c = os.path.join(h, ".config")
    return {"chrome": [os.path.join(c, "google-chrome")], "edge": [os.path.join(c, "microsoft-edge")],
            "brave": [os.path.join(c, "BraveSoftware", "Brave-Browser")],
            "firefox": [os.path.join(h, ".mozilla", "firefox")]}


def _newest_cookie_file(browser, roots):
    names = {"firefox": ("cookies.sqlite",), "safari": ("Cookies.binarycookies",)}.get(browser, ("Cookies",))
    best = 0
    for root in roots:
        if not os.path.isdir(root):
            continue
        for d, dirs, files in os.walk(root):
            if d[len(root):].count(os.sep) > 3:
                dirs[:] = []
                continue
            for n in names:
                if n in files:
                    f = os.path.join(d, n)
                    try:
                        with open(f, "rb"):
                            pass
                        best = max(best, os.path.getmtime(f))
                    except OSError:
                        pass
    return best


def installed_browsers():
    """쿠키가 실제로 있는 브라우저 이름(yt-dlp용)을 최근에 쓴 순서로."""
    found = []
    for b, roots in _browser_roots().items():
        t = _newest_cookie_file(b, roots)
        if t:
            found.append((t, b))
    return [b for t, b in sorted(found, reverse=True)]


def pick_browser(method):
    """고른 브라우저에 쿠키가 없으면 쿠키가 있는 다른 브라우저로. 하나도 없으면 None."""
    found = installed_browsers()
    want = LOGIN_BROWSERS.get(method)
    if want and want in found:
        return want
    return found[0] if found else None


def browser_label(b):
    for k, v in LOGIN_BROWSERS.items():
        if v == b:
            return k
    return b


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
    if method in LOGIN_BROWSERS or method == AUTO_LOGIN:
        b = pick_browser(method)
        return ["--cookies-from-browser", b] if b else []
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
