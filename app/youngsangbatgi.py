"""영상받기 — 치지직·유튜브·숲 영상을 링크로 받는 앱 (맥·윈도우)."""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

# ---------------------------------------------------------------------------
# yt-dlp 실행 모드: 앱이 자기 자신을 "--ytdlp" 로 다시 실행해서 다운로드를 맡김.
# 별도 프로세스라 일시정지·취소(프로세스 종료)가 깔끔하게 됨.
# ---------------------------------------------------------------------------
if len(sys.argv) > 1 and sys.argv[1] == "--ytdlp":
    log_path, out_path = os.environ.get("YSB_LOG"), os.environ.get("YSB_OUT")
    if log_path:
        f = open(log_path, "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stdout = sys.stderr = f
    if out_path:
        sys.stdout = open(out_path, "w", encoding="utf-8", errors="replace")
    import yt_dlp
    from yt_dlp.extractor.common import InfoExtractor

    # 치지직 일부 다시보기 오류(KeyError 'sourceURL') 패치:
    # 바이트 범위만 있는 SegmentList를 지워서 각 화질의 통째 mp4를 받게 함.
    _orig_parse_mpd = InfoExtractor._parse_mpd_periods

    def _patched_parse_mpd(self, mpd_doc, *args, **kwargs):
        for parent in mpd_doc.iter():
            for child in list(parent):
                if not str(child.tag).endswith("SegmentList"):
                    continue
                if any(str(c.tag).endswith("Initialization") and "sourceURL" not in c.attrib for c in child) or \
                        any(str(c.tag).endswith("SegmentURL") and "media" not in c.attrib for c in child):
                    parent.remove(child)
        return _orig_parse_mpd(self, mpd_doc, *args, **kwargs)

    InfoExtractor._parse_mpd_periods = _patched_parse_mpd
    try:
        import ysb_parallel
        ysb_parallel.install()
    except Exception as _e:  # 동시 다운로드가 안 되면 기본 방식으로
        sys.stderr.write("WARNING: 동시 다운로드 사용 불가: %s\n" % _e)
    code = yt_dlp.main(sys.argv[2:])
    try:
        sys.stdout.flush()
    except Exception:
        pass
    sys.exit(code)

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QAction, QDesktopServices, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QFileDialog, QFrame,
    QGridLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QTableWidget, QTableWidgetItem,
    QVBoxLayout, QWidget,
)

from common import (AUTO_LOGIN, browser_label, pick_browser, IS_MAC, IS_WIN, NO_WINDOW, base_ytdlp_args, find_tool, login_args, resource_dir,
                    self_command)
from version import RELEASES_URL, UPDATE_URL, __version__

APP_NAME = "영상받기"

QUALITIES = ["4K (2160p)", "1440p", "1080p", "720p", "프리미어용 (H.264)", "소리만 (mp3)"]
QUALITY_HEIGHT = {"4K (2160p)": 2160, "1440p": 1440, "1080p": 1080, "720p": 720}
LOGIN_METHODS = [AUTO_LOGIN, "크롬", "웨일", "엣지", "브레이브", "파이어폭스"] + (["사파리"] if IS_MAC else []) + ["cookies.txt 파일"]


# ---------------------------------------------------------------------------
# 경로
# ---------------------------------------------------------------------------
def data_dir():
    d = QStandardPaths.writableLocation(QStandardPaths.AppDataLocation)
    os.makedirs(d, exist_ok=True)
    # 예전 버전(1.1.3 이하)의 기록을 새 위치로 옮김
    try:
        import shutil
        old_org = "".join(map(chr, (98, 108, 117, 101, 45, 100, 111, 110, 103, 98, 117)))
        old = os.path.join(os.path.dirname(os.path.dirname(d)), old_org, os.path.basename(d))
        if os.path.isdir(old):
            if os.path.isfile(os.path.join(old, "history.json")) and not os.path.isfile(os.path.join(d, "history.json")):
                shutil.copy2(os.path.join(old, "history.json"), os.path.join(d, "history.json"))
            shutil.rmtree(os.path.dirname(old) if os.path.basename(os.path.dirname(old)) == old_org else old, ignore_errors=True)
    except Exception:
        pass
    return d


def default_folder():
    if IS_MAC and os.path.isdir("/Volumes/HLE"):
        return "/Volumes/HLE"
    movies = QStandardPaths.writableLocation(QStandardPaths.MoviesLocation)
    return movies if os.path.isdir(movies) else os.path.expanduser("~")


def extract_urls(text):
    seen, out = set(), []
    for u in re.findall(r"https?://[^\s\"<>]+", text or ""):
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


VIDEO_URL_RE = re.compile(
    r"^https?://([\w-]+\.)*("
    r"chzzk\.naver\.com/(video|clips|live)/|"
    r"(youtube\.com|youtube-nocookie\.com)/(watch\?|shorts/|live/|playlist\?|embed/)|youtu\.be/|"
    r"(sooplive\.co\.kr|sooplive\.com|afreecatv\.com)/(player|video|[\w-]+/\d+)|vod\.sooplive\.co\.kr/|vod\.afreecatv\.com/)",
    re.I)


def is_video_url(u):
    """자동으로 넣을 링크인지: 치지직·유튜브·숲 영상/재생목록 주소만."""
    return bool(VIDEO_URL_RE.match(u))


def parse_section(text):
    t = (text or "").strip()
    if not t:
        return None, True
    m = re.match(r"^([\d:.]+)\s*[-~]\s*([\d:.]+|끝|inf)$", t)
    if not m:
        return None, False
    end = "inf" if m.group(2) in ("끝", "inf") else m.group(2)
    label = (m.group(1) + "-" + ("끝" if end == "inf" else end)).replace(":", ".")
    return {"start": m.group(1), "end": end, "label": label}, True


def reveal(path):
    if IS_MAC:
        subprocess.Popen(["open", "-R", path])
    elif IS_WIN:
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
    else:
        QDesktopServices.openUrl(QUrl.fromLocalFile(os.path.dirname(path)))


def version_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "0")[:3])


# ---------------------------------------------------------------------------
# 다운로드 작업
# ---------------------------------------------------------------------------
def build_args(job, hist_file):
    # 받을 때는 [id] 를 붙여 두고(이어 받기·중복 방지), 다 받은 뒤 앱이 '날짜 제목' 으로 이름을 바꿈
    name = "%(playlist_title&{}/|)s%(playlist_index&{:02d} - |)s%(upload_date>%y.%m.%d&{} |)s%(title).150B"
    sec = job.get("section")
    if sec:
        name += " (구간 " + sec["label"] + ")"
    name += " [%(id)s]"
    q = job["quality"]
    a = ["-i", "--no-playlist", "--windows-filenames", "--no-colors", "--newline", "--progress",
         "-N", "8", "--retries", "20", "--fragment-retries", "50", "--retry-sleep", "fragment:exp=1:30",
         "--retry-sleep", "http:exp=1:30", "--socket-timeout", "60",
         "-P", job["dest"], "-o", name + ".%(ext)s",
         "--progress-template",
         "download:@@P %(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s|"
         "%(info.playlist_index)s|%(info.n_entries)s|%(info.title)s",
         "--no-write-playlist-metafiles",
         "--print-to-file",
         "after_move:@@D\t%(extractor_key)s\t%(playlist_id|)s\t%(playlist_title|)s\t%(playlist_index|)s\t"
         "%(n_entries|)s\t%(upload_date>%y.%m.%d|)s\t%(title)s\t%(filepath)s", hist_file] + base_ytdlp_args()
    if job.get("thumbnail"):
        # 가장 큰 섬네일을 골라 png 로 (화질 손실 없는 형식)
        a += ["--write-thumbnail", "--convert-thumbnails", "png"]
    if q.startswith("소리만"):
        a += ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"]
    else:
        a += ["--merge-output-format", "mp4"]
        if q.startswith("프리미어용"):
            a += ["-f", "bv*[vcodec^=avc]+ba[acodec^=mp4a]/b[vcodec^=avc]/bv*+ba/b", "-S", "res:1080,fps,proto"]
        else:
            h = QUALITY_HEIGHT.get(q, 1080)
            a += ["-f", "bv*+ba/b", "-S", "res:%d,fps,vcodec:h264,acodec:aac,proto" % h]
    if sec:
        a += ["--download-sections", "*%s-%s" % (sec["start"], sec["end"])]
        if job.get("precise"):
            a.append("--force-keyframes-at-cuts")
    if job.get("archive"):
        a += ["--download-archive", job["archive"]]
    a += login_args(job.get("login"), job.get("login_method"), job.get("cookie_file"))
    return a + job["urls"]


def finalize_name(path):
    """'날짜 제목 [id].mp4' → '날짜 제목.mp4' (같은 이름이 이미 있으면 [id] 그대로). 섬네일도 같이."""
    d, base = os.path.split(path)
    m = re.match(r"^(.*) \[[^\[\]]+\](\.[^.]+)$", base)
    if not m or not os.path.exists(path):
        return path
    stem_new, ext = m.group(1), m.group(2)
    new = os.path.join(d, stem_new + ext)
    if os.path.exists(new):
        return path
    try:
        os.replace(path, new)
    except OSError:
        return path
    old_stem = os.path.splitext(path)[0]
    for t in (".jpg", ".webp", ".png"):
        if os.path.exists(old_stem + t) and not os.path.exists(os.path.join(d, stem_new + t)):
            try:
                os.replace(old_stem + t, os.path.join(d, stem_new + t))
            except OSError:
                pass
    return new


class UpdateChecker(QThread):
    found = Signal(dict)
    failed = Signal(str)

    def run(self):
        if not UPDATE_URL:
            self.failed.emit("업데이트 주소가 아직 설정되지 않았어요.")
            return
        try:
            req = urllib.request.Request(UPDATE_URL + "?t=%d" % time.time(), headers={"User-Agent": "youngsangbatgi/" + __version__})
            with urllib.request.urlopen(req, timeout=8) as r:
                self.found.emit(json.loads(r.read().decode("utf-8")))
        except Exception as e:  # 네트워크 오류는 조용히 넘김
            self.failed.emit(str(e))


# ---------------------------------------------------------------------------
# 메인 창
# ---------------------------------------------------------------------------
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings("youngsangbatgi", APP_NAME)
        self.hist_path = os.path.join(data_dir(), "history.json")
        self.queue, self.cur, self.paused = [], None, False
        self.failed = []      # 이번에 실패한 항목 (앱을 끄면 사라짐)
        self.merges = []      # 파트 합치는 중
        self.live = []        # 받는 중·대기 줄
        self._live_key = None
        self.history = self.load_history()

        self.setWindowTitle(APP_NAME)
        self.resize(720, 760)
        root = QWidget()
        self.setCentralWidget(root)
        v = QVBoxLayout(root)
        v.setContentsMargins(20, 16, 20, 16)
        v.setSpacing(10)

        # --- 새 다운로드 ---
        self.links = QPlainTextEdit()
        self.links.setPlaceholderText("링크 (여러 개는 줄바꿈)")
        self.links.setFixedHeight(110)
        v.addWidget(self.links)

        g = QGridLayout()
        g.setHorizontalSpacing(10)
        self.login = QCheckBox("멤버십·연령제한 영상")
        self.login.setChecked(self.settings.value("login", False, type=bool))
        self.login_method = QComboBox()
        self.login_method.addItems(LOGIN_METHODS)
        self.login_method.setCurrentText(self.settings.value("login_method", "cookies.txt 파일" if IS_WIN else AUTO_LOGIN))
        if self.login_method.currentIndex() < 0:
            self.login_method.setCurrentText(AUTO_LOGIN)
        self.login_method.setToolTip("어느 브라우저에 로그인된 계정으로 받을지 골라요.\n윈도우에서는 크롬·엣지가 막혀 있는 경우가 많아서 cookies.txt 파일을 추천해요.")
        self.cookie_btn = QPushButton("cookies.txt 고르기…")
        self.cookie_file = self.settings.value("cookie_file", "")
        self.update_cookie_btn()
        g.addWidget(self.login, 0, 0)
        g.addWidget(self.login_method, 0, 1)
        g.addWidget(self.cookie_btn, 0, 2)

        g.addWidget(QLabel("화질"), 1, 0)
        self.quality = QComboBox()
        self.quality.addItems(QUALITIES)
        saved_q = self.settings.value("quality", "1080p")
        self.quality.setCurrentText(saved_q if saved_q in QUALITIES else "1080p")
        self.quality.setToolTip("고른 화질이 없는 영상은 그 아래에서 가장 높은 화질로 받아요.\n유튜브 1440p·4K는 VP9·AV1 코덱이라 프리미어에서 안 열릴 수 있어요 → ‘프리미어용’")
        g.addWidget(self.quality, 1, 1)
        self.thumb = QCheckBox("섬네일")
        self.thumb.setChecked(self.settings.value("thumbnail", False, type=bool))
        self.thumb.setToolTip("가장 큰 섬네일을 png로 받아요")
        self.merge = QCheckBox("파트 합치기")
        self.merge.setChecked(self.settings.value("merge_parts", True, type=bool))
        self.merge.setToolTip("숲처럼 다시보기가 part 1, part 2… 로 나뉘어 있으면\n다 받은 뒤 화질 손실 없이 하나의 파일로 이어 붙여요.\n(유튜브 재생목록은 합치지 않아요)")
        opt = QHBoxLayout()
        opt.addWidget(self.thumb)
        opt.addWidget(self.merge)
        opt.addStretch()
        g.addLayout(opt, 1, 2)

        g.addWidget(QLabel("구간"), 2, 0)
        self.section = QLineEdit()
        self.section.setPlaceholderText("1:02:30-1:15:00")
        sec_row = QHBoxLayout()
        sec_row.addWidget(self.section, 1)
        self.preview_btn = QPushButton("미리보기")
        self.preview_btn.setToolTip("첫 번째 링크를 앱에서 보면서 시작·끝을 프레임 단위로 골라요")
        sec_row.addWidget(self.preview_btn)
        g.addLayout(sec_row, 2, 1)
        self.precise = QCheckBox("정확하게 자르기")
        self.precise.setChecked(self.settings.value("precise", False, type=bool))
        self.precise.setToolTip("끄면 빠르지만 시작·끝이 몇 초 어긋날 수 있어요.\n켜면 정확히 자르는 대신 다시 인코딩해서 오래 걸려요.")
        g.addWidget(self.precise, 2, 2)

        g.addWidget(QLabel("저장 폴더"), 3, 0)
        self.folder = self.settings.value("folder", "") or default_folder()
        if not os.path.isdir(self.folder):
            self.folder = default_folder()
        self.folder_label = QLabel()
        self.folder_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.set_folder(self.folder)
        g.addWidget(self.folder_label, 3, 1)
        fb = QHBoxLayout()
        b1, b2 = QPushButton("바꾸기…"), QPushButton("열기")
        b1.clicked.connect(self.pick_folder)
        b2.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(self.folder)))
        fb.addWidget(b1)
        fb.addWidget(b2)
        g.addLayout(fb, 3, 2)
        g.setColumnStretch(1, 1)
        v.addLayout(g)

        row = QHBoxLayout()
        row.addStretch()
        self.go = QPushButton("받기")
        self.go.setDefault(True)
        self.go.setMinimumWidth(120)
        self.go.setShortcut(QKeySequence("Ctrl+Return"))
        self.go.setToolTip(("⌘" if IS_MAC else "Ctrl") + " + Enter · 받는 중에 누르면 대기열에 추가")
        row.addWidget(self.go)
        v.addLayout(row)

        v.addWidget(self.line())

        # --- 진행 상황 ---
        self.title = QLabel("받는 중인 영상이 없어요")
        self.title.setTextFormat(Qt.PlainText)
        v.addWidget(self.title)
        pr = QHBoxLayout()
        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setTextVisible(False)
        self.pause_btn, self.stop_btn = QPushButton("일시정지"), QPushButton("취소")
        pr.addWidget(self.bar, 1)
        pr.addWidget(self.pause_btn)
        pr.addWidget(self.stop_btn)
        v.addLayout(pr)
        self.detail = self.hint("")
        v.addWidget(self.detail)

        v.addWidget(self.line())

        # --- 기록 ---
        hr = QHBoxLayout()
        hr.addWidget(self.heading("목록"))
        hr.addStretch()
        del_btn, clear_btn = QPushButton("선택 삭제"), QPushButton("전체 지우기")
        repair_btn = QPushButton("파일 복구…")
        repair_btn.clicked.connect(lambda: self.open_repair())
        hr.addWidget(repair_btn)
        hr.addWidget(del_btn)
        hr.addWidget(clear_btn)
        v.addLayout(hr)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["날짜", "제목", "화질", "상태"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setAlternatingRowColors(True)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        h.setSectionResizeMode(2, QHeaderView.ResizeToContents)
        h.setSectionResizeMode(3, QHeaderView.ResizeToContents)
        v.addWidget(self.table, 1)

        # 연결
        self.cookie_btn.clicked.connect(self.pick_cookie)
        self.login.toggled.connect(self.update_login_ui)
        self.login_method.currentTextChanged.connect(self.update_login_ui)
        self.go.clicked.connect(self.start)
        self.pause_btn.clicked.connect(self.toggle_pause)
        self.stop_btn.clicked.connect(self.cancel)
        del_btn.clicked.connect(self.delete_selected)
        clear_btn.clicked.connect(self.clear_history)
        self.table.cellDoubleClicked.connect(self.open_history_item)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self.history_menu)
        self.preview_btn.clicked.connect(self.open_preview)
        delete_action = QAction(self.table)
        delete_action.setShortcuts([QKeySequence.Delete, QKeySequence(Qt.Key_Backspace)])
        delete_action.setShortcutContext(Qt.WidgetShortcut)
        delete_action.triggered.connect(self.delete_selected)
        self.table.addAction(delete_action)

        self.build_menu()
        self.update_login_ui()
        self.sync_buttons()
        self.render_history()

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(500)
        QTimer.singleShot(1500, lambda: self.check_update(manual=False))

    # ----- 작은 UI 도우미 -----
    def heading(self, t):
        l = QLabel(t)
        f = l.font()
        f.setBold(True)
        f.setPointSize(f.pointSize() + 1)
        l.setFont(f)
        return l

    def hint(self, t):
        l = QLabel(t)
        l.setStyleSheet("color: palette(placeholder-text);")
        l.setWordWrap(True)
        return l

    def line(self):
        f = QFrame()
        f.setFrameShape(QFrame.HLine)
        f.setFrameShadow(QFrame.Sunken)
        return f

    def build_menu(self):
        m = self.menuBar().addMenu("도움말" if not IS_MAC else "영상받기")
        r = QAction("파일 복구…", self)
        r.triggered.connect(lambda: self.open_repair())
        m.addAction(r)
        a = QAction("업데이트 확인…", self)
        a.triggered.connect(lambda: self.check_update(manual=True))
        m.addAction(a)
        b = QAction("영상받기 정보", self)
        b.setMenuRole(QAction.AboutRole)
        b.triggered.connect(lambda: QMessageBox.about(self, APP_NAME, "%s %s\n치지직·유튜브·숲 영상 받기" % (APP_NAME, __version__)))
        m.addAction(b)

    def set_folder(self, p):
        self.folder = p
        self.folder_label.setText(p)
        self.folder_label.setToolTip(p)

    def pick_folder(self):
        p = QFileDialog.getExistingDirectory(self, "저장할 폴더 고르기", self.folder)
        if p:
            self.set_folder(p)

    def pick_cookie(self):
        p, _ = QFileDialog.getOpenFileName(self, "cookies.txt 고르기", os.path.expanduser("~"), "텍스트 파일 (*.txt);;모든 파일 (*)")
        if p:
            self.cookie_file = p
            self.settings.setValue("cookie_file", p)
            self.update_cookie_btn()

    def update_cookie_btn(self):
        self.cookie_btn.setText(os.path.basename(self.cookie_file) if self.cookie_file else "cookies.txt 고르기…")
        self.cookie_btn.setToolTip(self.cookie_file or "크롬 확장 ‘Get cookies.txt LOCALLY’로 유튜브·치지직에서 내보낸 파일")

    def update_login_ui(self, *_):
        on = self.login.isChecked()
        self.login_method.setEnabled(on)
        self.cookie_btn.setVisible(on and self.login_method.currentText() == "cookies.txt 파일")

    # ----- 업데이트 -----
    def check_update(self, manual):
        self.updater = UpdateChecker()
        self.updater.found.connect(lambda info: self.on_update(info, manual))
        if manual:
            self.updater.failed.connect(lambda e: QMessageBox.information(self, "업데이트 확인", "업데이트를 확인하지 못했어요.\n" + e))
        self.updater.start()

    def on_update(self, info, manual):
        latest = str(info.get("version", ""))
        if version_tuple(latest) <= version_tuple(__version__):
            if manual:
                QMessageBox.information(self, "업데이트 확인", "최신 버전(%s)을 쓰고 있어요." % __version__)
            return
        if not manual and self.settings.value("skip_version", "") == latest:
            return
        box = QMessageBox(self)
        box.setWindowTitle("업데이트")
        box.setText("새 버전 %s이 나왔어요 (지금 %s)" % (latest, __version__))
        notes = info.get("notes", "")
        box.setInformativeText((("바뀐 점:\n" + notes + "\n\n") if notes else "") + "다운로드 페이지에서 새 버전을 받아 기존 앱을 바꿔주세요.")
        dl = box.addButton("다운로드", QMessageBox.AcceptRole)
        later = box.addButton("나중에", QMessageBox.RejectRole)
        skip = box.addButton("이 버전 건너뛰기", QMessageBox.DestructiveRole)
        box.setDefaultButton(dl)
        box.exec()
        if box.clickedButton() == dl:
            QDesktopServices.openUrl(QUrl(info.get("url") or RELEASES_URL))
        elif box.clickedButton() == skip:
            self.settings.setValue("skip_version", latest)

    # ----- 다운로드 -----
    def start(self):
        urls = extract_urls(self.links.toPlainText())
        if not urls:
            QMessageBox.warning(self, APP_NAME, "링크를 찾지 못했어요.\nhttps:// 로 시작하는 주소를 넣어주세요.")
            return
        if not os.path.isdir(self.folder):
            QMessageBox.warning(self, APP_NAME, "저장 폴더를 찾을 수 없어요.\n%s\n외장 디스크가 연결돼 있는지 확인하거나 ‘바꾸기…’로 다른 폴더를 고르세요." % self.folder)
            return
        sec, ok = parse_section(self.section.text())
        if not ok:
            QMessageBox.warning(self, APP_NAME, "구간 형식이 맞지 않아요.\n예: 1:02:30-1:15:00  또는  45:00-끝\n비워두면 영상 전체를 받아요.")
            return
        method = self.login_method.currentText()
        if self.login.isChecked() and method == "cookies.txt 파일" and not os.path.isfile(self.cookie_file or ""):
            QMessageBox.warning(self, APP_NAME, "cookies.txt 파일을 먼저 골라주세요.")
            return
        use_login = self.login.isChecked()
        if use_login and method != "cookies.txt 파일":
            b = pick_browser(method)
            if not b:
                use_login = False  # 로그인 정보를 못 찾으면 로그인 없이 받기
            elif method != AUTO_LOGIN and browser_label(b) != method:
                method = browser_label(b)
        job = {"urls": urls, "dest": self.folder, "quality": self.quality.currentText(),
               "login": use_login, "login_method": method, "cookie_file": self.cookie_file,
               "section": sec, "precise": self.precise.isChecked(), "thumbnail": self.thumb.isChecked(),
               "merge": self.merge.isChecked()}
        for k, val in (("folder", self.folder), ("quality", job["quality"]), ("login", self.login.isChecked()),
                       ("login_method", method), ("precise", job["precise"]), ("thumbnail", job["thumbnail"]),
                       ("merge_parts", job["merge"])):
            self.settings.setValue(k, val)
        self.queue.append(job)
        self.render_history()
        self.links.clear()
        self.section.clear()
        if self.paused:
            self.detail.setText("일시정지 중이에요 · 남은 작업 %d건" % len(self.queue))
        elif not self.cur:
            self.start_next()

    def start_next(self):
        if self.paused:
            self.cur = None
            self.title.setText("일시정지됨 · ‘다시 받기’를 누르면 멈춘 곳부터 이어서 받아요")
            self.detail.setText("남은 작업 %d건" % len(self.queue) if self.queue else "")
            self.sync_buttons()
            return
        if not self.queue:
            self.cur = None
            self.bar.setValue(0)
            self.title.setText("받는 중인 영상이 없어요")
            self.detail.setText("")
            self.sync_buttons()
            return
        job = self.queue.pop(0)
        if not job.get("archive"):
            job["archive"] = os.path.join(tempfile.mkdtemp(prefix="ysb-arc-"), "done.txt")
        tmp = tempfile.mkdtemp(prefix="ysb-")
        log, hist = os.path.join(tmp, "log.txt"), os.path.join(tmp, "done.tsv")
        open(log, "w").close()
        open(hist, "w").close()
        env = dict(os.environ, YSB_LOG=log, PYTHONIOENCODING="utf-8")
        kw = {}
        if IS_WIN:
            kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        try:
            proc = subprocess.Popen(self_command() + build_args(job, hist), cwd=job["dest"], env=env,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        except Exception as e:
            QMessageBox.critical(self, APP_NAME, "다운로드를 시작하지 못했어요.\n" + str(e))
            self.start_next()
            return
        has_pl = any(re.search(r"[?&]list=", u) and not re.search(r"[?&]v=|youtu\.be/", u) for u in job["urls"])
        self.cur = {"job": job, "proc": proc, "log": log, "hist": hist, "log_pos": 0, "hist_pos": 0,
                    "buf": "", "done": 0, "pct": 0.0, "speed": "", "eta": "", "title": "준비 중…",
                    "pl_i": 0, "pl_n": 0, "errors": [], "has_pl": has_pl, "pausing": False, "stopped": False}
        self.bar.setValue(0)
        self.title.setText("다시 시도 중… (%d/3) 새 주소를 받아 멈춘 곳부터 이어 받아요" % job["retry"] if job.get("retry") else "준비 중…")
        self.sync_buttons()
        self.render_history()

    def read_new(self, path, pos_key):
        try:
            with open(path, "rb") as f:
                f.seek(self.cur[pos_key])
                data = f.read()
        except OSError:
            return ""
        # 마지막 줄이 덜 써졌을 수 있으니 줄바꿈까지만 읽음
        cut = max(data.rfind(b"\n"), data.rfind(b"\r"))
        if cut < 0:
            return ""
        self.cur[pos_key] += cut + 1
        return data[:cut + 1].decode("utf-8", errors="replace")

    def tick(self):
        if self.merges:
            self.check_merges()
        if not self.cur:
            return
        c = self.cur
        for line in re.split(r"[\r\n]+", self.read_new(c["log"], "log_pos")):
            if line.startswith("@@P "):
                p = line[4:].split("|")
                try:
                    c["pct"] = float(re.sub(r"[^\d.]", "", p[0]) or c["pct"])
                except ValueError:
                    pass
                c["speed"] = p[1].strip() if len(p) > 1 else ""
                c["eta"] = p[2].strip() if len(p) > 2 else ""
                c["pl_i"] = int(p[3]) if len(p) > 3 and p[3].strip().isdigit() else 0
                c["pl_n"] = int(p[4]) if len(p) > 4 and p[4].strip().isdigit() else 0
                if len(p) > 5:
                    c["title"] = "|".join(p[5:]).strip()
            elif line.startswith("ERROR"):
                e = re.sub(r"^ERROR:\s*", "", line)
                if e not in c["errors"]:
                    c["errors"].append(e)
        for line in self.read_new(c["hist"], "hist_pos").splitlines():
            if "\t" in line:
                f = line.split("\t")
                if f[0] == "@@D" and len(f) >= 9:
                    item = {"extractor": f[1], "pl_id": f[2], "pl_title": f[3], "pl_index": f[4],
                            "n_entries": f[5], "date": f[6], "title": f[7], "path": "\t".join(f[8:]).strip()}
                    title, path = item["title"], item["path"]
                else:
                    title, path = line.split("\t", 1)
                    item = None
                path = finalize_name(path.strip())
                if item is not None:
                    item["path"] = path
                    c["job"].setdefault("items", []).append(item)
                c["done"] += 1
                q = c["job"]["quality"] + (" · 구간" if c["job"].get("section") else "")
                self.add_history(title, path, q)
        if c["proc"].poll() is not None:
            self.finish()
            return
        total = len(c["job"]["urls"])
        parts = []
        if c["pl_n"]:
            parts.append("재생목록 %s/%d" % (c["pl_i"] or "?", c["pl_n"]))
        parts.append("%d개 받음" % c["done"] if c["has_pl"] else "%d/%d번째" % (min(total, c["done"] + 1), total))
        parts.append("%.1f%%" % c["pct"])
        if c["speed"] and not re.search(r"unknown|N/A", c["speed"], re.I):
            parts.append(c["speed"])
        if c["eta"] and not re.search(r"unknown|N/A", c["eta"], re.I):
            parts.append("남은 시간 " + c["eta"])
        if c["pct"] >= 100:
            parts.append("합치는 중일 수 있어요")
        if self.queue:
            parts.append("대기 %d건" % len(self.queue))
        if c["errors"]:
            parts.append("오류 %d건" % len(c["errors"]))
        self.title.setText(c["title"])
        self.bar.setValue(int(c["pct"] * 10))
        self.detail.setText("  ·  ".join(parts))
        self.refresh_live()

    def finish(self):
        c = self.cur
        code = c["proc"].returncode
        done_msg = None
        if c["pausing"]:
            self.queue.insert(0, c["job"])
        elif c["stopped"]:
            pass
        elif code == 0 and not c["errors"]:
            done_msg = "%d개 다 받았어요" % max(c["done"], len(c["job"].get("items", [])))
        elif c["job"].get("login") and re.search(r"cookies database|could not find .* cookies|failed to decrypt|cookies-from-browser|keychain", " ".join(c["errors"]), re.I):
            # 브라우저 로그인 정보를 못 읽으면 바로 로그인 없이 다시 받기
            c["job"]["login"] = False
            c["job"]["last_errors"] = c["errors"]
            self.queue.insert(0, c["job"])
            self.retrying = True
            self.retry_now = True
        elif c["job"].get("retry", 0) < 3:
            # 주소 만료·연결 끊김 대비: 새 주소를 받아 멈춘 곳부터 이어 받기 (다 받은 건 건너뜀)
            c["job"]["retry"] = c["job"].get("retry", 0) + 1
            c["job"]["last_errors"] = c["errors"]
            self.queue.insert(0, c["job"])
            self.retrying = True
        else:
            for e in c["errors"]:
                self.failed.insert(0, {"date": time.strftime("%m/%d %H:%M"), "title": e[:160],
                                       "quality": self.job_quality(c["job"])})
            msg = "\n\n".join(c["errors"][:4]) or "자세한 오류가 남지 않았어요."
            if re.search(r"cookie|login|member|sign in|bot|private", msg, re.I):
                msg += "\n\n멤버십·로그인 영상이면 ‘멤버십·연령제한 영상’을 체크하고 로그인 방법을 확인한 뒤 다시 받아보세요."
            QApplication.beep()
            QMessageBox.warning(self, APP_NAME, "일부 영상을 받지 못했어요 (%d개 받음)\n\n%s" % (c["done"], msg))
        if not c["pausing"] and not c["stopped"] and c["job"].get("merge") and c["job"] not in self.queue:
            self.merge_parts(c["job"].get("items", []), c["job"])
        self.cur = None
        if getattr(self, "retrying", False):
            self.retrying = False
            if getattr(self, "retry_now", False):
                self.retry_now = False
                self.start_next()
                self.render_history()
                return
            self.title.setText("연결이 끊겨서 10초 뒤에 이어 받아요…")
            self.sync_buttons()
            self.render_history()
            QTimer.singleShot(10000, lambda: (None if self.cur or self.paused else self.start_next()))
            return
        self.start_next()
        self.render_history()
        if done_msg:
            self.notify(done_msg if not self.cur else "이전 작업 " + done_msg)

    # ----- 파트 합치기 -----
    def merge_parts(self, items, job):
        groups = {}
        for it in items:
            if not it.get("pl_id") or str(it.get("extractor", "")).lower().startswith("youtube"):
                continue
            groups.setdefault(it["pl_id"], []).append(it)
        for pl_id, parts in groups.items():
            if len(parts) < 2:
                continue
            n = parts[0].get("n_entries") or ""
            if n.isdigit() and len(parts) < int(n):
                self.failed.insert(0, {"date": time.strftime("%m/%d %H:%M"), "quality": self.job_quality(job),
                                       "title": "파트 %d/%s개만 받아서 합치지 않았어요: %s" % (len(parts), n, parts[0]["pl_title"])})
                continue
            parts.sort(key=lambda x: int(x["pl_index"]) if str(x["pl_index"]).isdigit() else 0)
            if not all(os.path.isfile(x["path"]) for x in parts):
                continue
            self.start_merge(parts, job)

    def start_merge(self, parts, job):
        ffmpeg = find_tool("ffmpeg")
        if not ffmpeg:
            return
        base = parts[0]
        name = re.sub(r'[\\/:*?"<>|]', "_", ("%s %s" % (base["date"], base["pl_title"])).strip()) or "합친 영상"
        ext = os.path.splitext(base["path"])[1] or ".mp4"
        out = os.path.join(job["dest"], name + ext)
        i = 2
        while os.path.exists(out):
            out = os.path.join(job["dest"], "%s (%d)%s" % (name, i, ext))
            i += 1
        tmp = tempfile.mkdtemp(prefix="ysb-merge-")
        lst = os.path.join(tmp, "list.txt")
        with open(lst, "w", encoding="utf-8") as f:
            for x in parts:
                f.write("file '%s'\n" % x["path"].replace("'", "'\\''"))
        args = [ffmpeg, "-hide_banner", "-y", "-f", "concat", "-safe", "0", "-i", lst, "-map", "0", "-c", "copy",
                "-movflags", "+faststart", out]
        kw = {"creationflags": NO_WINDOW} if IS_WIN else {}
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **kw)
        self.merges.append({"proc": proc, "parts": parts, "out": out, "job": job, "title": base["pl_title"]})
        self.render_history()

    def check_merges(self):
        changed = False
        for m in list(self.merges):
            if m["proc"].poll() is None:
                continue
            self.merges.remove(m)
            changed = True
            ok = m["proc"].returncode == 0 and os.path.isfile(m["out"]) and \
                os.path.getsize(m["out"]) >= 0.97 * sum(os.path.getsize(x["path"]) for x in m["parts"] if os.path.isfile(x["path"]))
            q = self.job_quality(m["job"])
            if not ok:
                self.failed.insert(0, {"date": time.strftime("%m/%d %H:%M"), "quality": q,
                                       "title": "합치기 실패 (파트 파일은 그대로 있어요): " + m["title"]})
                try:
                    if os.path.isfile(m["out"]):
                        os.remove(m["out"])
                except OSError:
                    pass
                continue
            # 섬네일: 첫 파트 것을 합친 파일 이름으로
            first_stem = os.path.splitext(m["parts"][0]["path"])[0]
            out_stem = os.path.splitext(m["out"])[0]
            for t in (".jpg", ".webp", ".png"):
                if os.path.isfile(first_stem + t) and not os.path.exists(out_stem + t):
                    try:
                        os.replace(first_stem + t, out_stem + t)
                    except OSError:
                        pass
            # 파트 파일·남은 섬네일·빈 폴더 정리
            folders = set()
            part_paths = set()
            for x in m["parts"]:
                part_paths.add(x["path"])
                folders.add(os.path.dirname(x["path"]))
                stem = os.path.splitext(x["path"])[0]
                for f in (x["path"], stem + ".jpg", stem + ".webp", stem + ".png"):
                    try:
                        if os.path.isfile(f):
                            os.remove(f)
                    except OSError:
                        pass
            for d in folders:
                if os.path.normpath(d) != os.path.normpath(m["job"]["dest"]):
                    try:
                        os.rmdir(d)
                    except OSError:
                        pass
            self.history = [h for h in self.history if h.get("path") not in part_paths]
            self.add_history("%s (파트 %d개 합침)" % (m["title"], len(m["parts"])), m["out"], q)
        if changed:
            self.render_history()

    def notify(self, text):
        QApplication.beep()
        QApplication.alert(self)
        if not self.cur:
            self.title.setText("✅ " + text)
        if IS_MAC:
            subprocess.Popen(["osascript", "-e", 'display notification "%s" with title "영상받기" sound name "Glass"' % text])

    def kill(self):
        if self.cur and self.cur["proc"].poll() is None:
            p = self.cur["proc"]
            if IS_WIN:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], creationflags=0x08000000,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                p.terminate()

    def toggle_pause(self):
        if self.paused:
            self.paused = False
            self.start_next()
            return
        if not self.cur:
            return
        self.paused = True
        self.cur["pausing"] = True
        self.title.setText("멈추는 중…")
        self.kill()
        self.sync_buttons()
        self.refresh_live()

    def cancel(self):
        if not self.cur and not self.paused:
            return
        r = QMessageBox.question(self, APP_NAME, "다운로드를 취소할까요?\n\n받는 중이거나 남은 작업이 모두 취소돼요. 받다 만 조각 파일은 폴더에 남아서, 같은 링크로 다시 받으면 이어서 받아져요.",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r != QMessageBox.Yes:
            return
        self.queue, self.paused = [], False
        if self.cur:
            self.cur["stopped"] = True
            self.kill()
        else:
            self.start_next()

    def sync_buttons(self):
        busy = bool(self.cur) or self.paused
        self.pause_btn.setEnabled(busy)
        self.pause_btn.setText("다시 받기" if self.paused else "일시정지")
        self.stop_btn.setEnabled(busy)

    # ----- 미리보기·복구 -----
    def open_preview(self):
        urls = extract_urls(self.links.toPlainText())
        if not urls:
            QMessageBox.information(self, APP_NAME, "링크 칸에 영상 링크를 먼저 넣어주세요.\n(여러 개면 첫 번째 링크로 미리봐요)")
            return
        from preview import PreviewDialog
        extra = login_args(self.login.isChecked(), self.login_method.currentText(), self.cookie_file)
        dlg = PreviewDialog(self, urls[0], extra, precise=self.precise.isChecked(),
                            quality=self.settings.value("preview_quality", "720p"))
        if dlg.exec() and dlg.result_text:
            self.section.setText(dlg.result_text)
            self.precise.setChecked(dlg.precise.isChecked())
        self.settings.setValue("preview_quality", dlg.qbox.currentText())

    def open_repair(self, path=None):
        from repair import RepairDialog
        self.repair_dlg = RepairDialog(self, path)
        self.repair_dlg.show()

    def history_menu(self, pos):
        trow = self.table.rowAt(pos.y())
        row = self.history_index(trow)
        if row < 0:
            return
        from PySide6.QtWidgets import QMenu
        m = QMenu(self)
        p = self.history[row].get("path", "")
        a1 = m.addAction("파일 위치 보기")
        a2 = m.addAction("이 파일 복구…")
        a3 = m.addAction("기록에서 삭제")
        act = m.exec(self.table.viewport().mapToGlobal(pos))
        if act == a1:
            self.open_history_item(trow, 0)
        elif act == a2:
            self.open_repair(p if os.path.exists(p) else None)
        elif act == a3:
            self.table.selectRow(trow)
            self.delete_selected()

    # ----- 기록 -----
    def load_history(self):
        try:
            with open(self.hist_path, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return []

    def save_history(self):
        tmp = self.hist_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.history, f, ensure_ascii=False, indent=1)
        os.replace(tmp, self.hist_path)

    def add_history(self, title, path, q):
        self.history = [h for h in self.history if h.get("path") != path]
        self.history.insert(0, {"date": time.strftime("%m/%d %H:%M"), "title": title, "quality": q, "path": path})
        self.save_history()
        self.render_history()

    def job_quality(self, job):
        return job["quality"] + (" · 구간" if job.get("section") else "")

    def build_live(self):
        rows = []
        c = self.cur
        if c:
            job = c["job"]
            q = self.job_quality(job)
            st = "멈추는 중" if c["pausing"] else ("받는 중 %.0f%%" % c["pct"])
            if job.get("retry"):
                st += " (다시 시도 %d/3)" % job["retry"]
            rows.append(("", c["title"], q, st))
            if c["has_pl"]:
                if c["pl_n"] and c["pl_i"]:
                    left = c["pl_n"] - c["pl_i"]
                    if left > 0:
                        rows.append(("", "재생목록 남은 영상 %d개" % left, q, "대기"))
            else:
                for u in job["urls"][c["done"] + 1:]:
                    rows.append(("", u, q, "대기"))
        for job in self.queue:
            st = "일시정지" if self.paused else "대기"
            for u in job["urls"]:
                rows.append(("", u, self.job_quality(job), st))
        for m in self.merges:
            rows.append(("", "%s (파트 %d개)" % (m["title"], len(m["parts"])), self.job_quality(m["job"]), "합치는 중"))
        for f in self.failed:
            rows.append((f["date"], f["title"], f["quality"], "실패"))
        return rows

    def refresh_live(self):
        live = self.build_live()
        key = tuple(live)
        if key == self._live_key:
            return
        same_shape = self._live_key is not None and len(key) == len(self._live_key)
        self._live_key = key
        self.live = live
        if same_shape:  # 진행률만 바뀐 경우 깜빡임 없이 글자만 바꿈
            for r, row in enumerate(live):
                for col, val in enumerate(row):
                    it = self.table.item(r, col)
                    if it and it.text() != val:
                        it.setText(val)
            return
        self.render_history()

    def render_history(self):
        from PySide6.QtGui import QBrush, QColor
        self.live = self.build_live()
        self._live_key = tuple(self.live)
        n = len(self.live)
        self.table.setRowCount(n + len(self.history))
        colors = {"대기": "#8a8a8a", "일시정지": "#b07d00", "실패": "#d03030"}
        for r, row in enumerate(self.live):
            for col, val in enumerate(row):
                it = QTableWidgetItem(val)
                st = row[3]
                color = colors.get(st) or ("#1f7ae0" if st.startswith("받는 중") or st in ("멈추는 중", "합치는 중") else None)
                if color:
                    it.setForeground(QBrush(QColor(color)))
                if col == 1 and st == "실패":
                    it.setToolTip(val)
                self.table.setItem(r, col, it)
        for i, h in enumerate(self.history):
            r = n + i
            for col, k in enumerate(("date", "title", "quality")):
                it = QTableWidgetItem(h.get(k, ""))
                if k == "title":
                    it.setToolTip(h.get("path", ""))
                self.table.setItem(r, col, it)
            self.table.setItem(r, 3, QTableWidgetItem("완료"))

    def history_index(self, row):
        """표의 줄 번호 → 기록 번호 (받는 중·대기·실패 줄이면 -1)."""
        i = row - len(self.live)
        return i if 0 <= i < len(self.history) else -1

    def open_history_item(self, row, _col):
        row = self.history_index(row)
        if row >= 0:
            p = self.history[row].get("path", "")
            if os.path.exists(p):
                reveal(p)
            else:
                QMessageBox.information(self, APP_NAME, "파일을 찾을 수 없어요.\n%s\n옮겨졌거나 지워졌을 수 있어요. 외장 디스크도 확인하세요." % p)

    def delete_selected(self):
        sel = sorted({i.row() for i in self.table.selectedIndexes()})
        n_live = len(self.live)
        fail_start = n_live - len(self.failed)
        drop_failed = {r - fail_start for r in sel if fail_start <= r < n_live}
        if drop_failed:
            self.failed = [f for i, f in enumerate(self.failed) if i not in drop_failed]
        rows = [self.history_index(r) for r in sel if self.history_index(r) >= 0]
        if not rows and drop_failed:
            self.render_history()
            return
        if not rows:
            QMessageBox.information(self, APP_NAME, "지울 기록을 먼저 골라주세요.\n%s 또는 Shift를 누르고 클릭하면 여러 줄을 고를 수 있어요." % ("⌘" if IS_MAC else "Ctrl"))
            return
        drop = set(rows)
        self.history = [h for i, h in enumerate(self.history) if i not in drop]
        self.save_history()
        self.render_history()

    def clear_history(self):
        if self.failed:
            self.failed = []
        if not self.history:
            self.render_history()
            return
        r = QMessageBox.question(self, APP_NAME, "다운로드 기록을 전부 지울까요?\n목록만 지워지고, 받은 영상 파일은 그대로 남아요.",
                                 QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if r == QMessageBox.Yes:
            self.history = []
            self.save_history()
            self.render_history()

    def closeEvent(self, e):
        if self.merges and not self.cur:
            r = QMessageBox.question(self, APP_NAME, "파트를 합치는 중이에요. 지금 끄면 합치기가 취소되고 파트 파일은 그대로 남아요. 종료할까요?",
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                e.ignore()
                return
            for m in self.merges:
                m["proc"].kill()
        if self.cur:
            r = QMessageBox.question(self, APP_NAME, "받는 중인 영상이 있어요. 종료할까요?\n다음에 같은 링크로 받으면 이어서 받아져요.",
                                     QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
            if r != QMessageBox.Yes:
                e.ignore()
                return
            self.cur["stopped"] = True
            self.kill()
        e.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName("youngsangbatgi")
    icon = os.path.join(resource_dir(), "assets", "icon.png")
    if os.path.isfile(icon):
        app.setWindowIcon(QIcon(icon))
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
