"""파일 복구 창: 열리지 않거나 이상한 녹화본·다운로드 파일 고치기.

자동 순서
1) 검사(ffprobe). MP4 인덱스(moov)가 없으면 → 참고 파일(같은 설정으로 녹화된 정상 파일)로 untrunc 복구
2) 다시 정리(remux): 화질 그대로 시간 정보·인덱스를 새로 써서 탐색 안 됨·길이 이상·프리미어 안 열림 해결
3) (선택) 다시 인코딩: 일정한 프레임 속도로 새로 만들어 화면 떨림·프레임 순서·싱크 밀림 해결 (느림)
"""
import json
import os
import re
import subprocess

from PySide6.QtCore import QProcess, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
    QPushButton, QVBoxLayout,
)

from common import IS_MAC, NO_WINDOW, find_tool

VIDEO_FILTER = "영상 파일 (*.mp4 *.mov *.m4v *.mkv *.ts *.flv *.webm);;모든 파일 (*)"


def probe(path):
    ffprobe = find_tool("ffprobe")
    if not ffprobe:
        return None, "ffprobe 를 찾을 수 없어요."
    try:
        p = subprocess.run([ffprobe, "-v", "error", "-show_entries",
                            "format=duration,format_name:stream=codec_type,codec_name,avg_frame_rate,r_frame_rate,width,height",
                            "-of", "json", path], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120, creationflags=NO_WINDOW)
    except Exception as e:
        return None, str(e)
    try:
        info = json.loads(p.stdout or "{}")
    except ValueError:
        info = {}
    return (info if info.get("streams") else None), (p.stderr or "").strip()


def frame_rate(info):
    for s in (info or {}).get("streams", []):
        if s.get("codec_type") == "video":
            for k in ("avg_frame_rate", "r_frame_rate"):
                r = s.get(k) or "0/1"
                try:
                    n, d = r.split("/")
                    v = float(n) / float(d or 1)
                except (ValueError, ZeroDivisionError):
                    continue
                if 1 < v < 241:
                    for std in (23.976, 24, 25, 29.97, 30, 50, 59.94, 60, 120):
                        if abs(v - std) < 0.6:
                            return std
                    return round(v, 3)
    return None


def unique_path(path):
    if not os.path.exists(path):
        return path
    stem, ext = os.path.splitext(path)
    i = 2
    while os.path.exists("%s (%d)%s" % (stem, i, ext)):
        i += 1
    return "%s (%d)%s" % (stem, i, ext)


class DropBox(QFrame):
    dropped = Signal(str)

    def __init__(self, text):
        super().__init__()
        self.setAcceptDrops(True)
        self.setFrameShape(QFrame.StyledPanel)
        self.setMinimumHeight(70)
        lay = QVBoxLayout(self)
        self.label = QLabel(text)
        self.label.setAlignment(Qt.AlignCenter)
        self.label.setWordWrap(True)
        lay.addWidget(self.label)

    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()

    def dropEvent(self, e):
        urls = e.mimeData().urls()
        if urls and urls[0].isLocalFile():
            self.dropped.emit(urls[0].toLocalFile())


class RepairDialog(QDialog):
    def __init__(self, parent=None, path=None):
        super().__init__(parent)
        self.setWindowTitle("파일 복구")
        self.resize(640, 560)
        self.src = None
        self.ref = None
        self.steps = []
        self.proc = None
        self.temp_files = []
        self.duration = 0.0

        v = QVBoxLayout(self)
        v.addWidget(QLabel("열리지 않거나 이상한 영상 파일을 고쳐요. 원본은 그대로 두고, 같은 폴더에 ‘_복구’ 파일을 새로 만들어요."))

        self.src_box = DropBox("고칠 파일을 여기로 끌어다 놓거나 ‘파일 고르기’를 누르세요")
        self.src_box.dropped.connect(self.set_src)
        v.addWidget(self.src_box)
        b = QPushButton("파일 고르기…")
        b.clicked.connect(lambda: self.pick(self.set_src))
        v.addWidget(b)

        self.ref_box = DropBox("참고 파일 (필요할 때만): 같은 장비·같은 설정으로 녹화한 정상 파일\n파일 인덱스(moov)가 없어 아예 안 열리는 파일을 고칠 때 써요")
        self.ref_box.dropped.connect(self.set_ref)
        v.addWidget(self.ref_box)
        b2 = QPushButton("참고 파일 고르기…")
        b2.clicked.connect(lambda: self.pick(self.set_ref))
        v.addWidget(b2)

        self.reencode = QCheckBox("다시 인코딩까지 하기 — 화면 떨림·프레임 순서·싱크 밀림·프리미어 호환 문제 해결 (느림)")
        v.addWidget(self.reencode)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        v.addWidget(self.bar)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(400)
        v.addWidget(self.log, 1)

        row = QHBoxLayout()
        row.addStretch()
        self.stop_btn = QPushButton("중지")
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self.stop)
        self.go = QPushButton("복구 시작")
        self.go.clicked.connect(self.start)
        close = QPushButton("닫기")
        close.clicked.connect(self.close)
        row.addWidget(self.stop_btn)
        row.addWidget(self.go)
        row.addWidget(close)
        v.addLayout(row)

        if path:
            self.set_src(path)

    # ----- 파일 -----
    def pick(self, fn):
        p, _ = QFileDialog.getOpenFileName(self, "파일 고르기", os.path.expanduser("~"), VIDEO_FILTER)
        if p:
            fn(p)

    def set_src(self, p):
        self.src = p
        self.src_box.label.setText("고칠 파일: " + os.path.basename(p))
        info, err = probe(p)
        if info:
            d = float(info.get("format", {}).get("duration") or 0)
            fr = frame_rate(info)
            self.say("검사: 열리는 파일이에요 (길이 %s, %s). 다시 정리로 고쳐볼게요." % (
                "%.0f분" % (d / 60) if d else "알 수 없음", ("%sfps" % fr) if fr else "프레임 속도 알 수 없음"))
        else:
            self.say("검사: 파일을 열 수 없어요. " + self.explain(err))

    def set_ref(self, p):
        self.ref = p
        self.ref_box.label.setText("참고 파일: " + os.path.basename(p))

    def explain(self, err):
        if "moov atom not found" in err:
            return "MP4 인덱스(moov)가 없어요 — 녹화나 업로드·다운로드가 중간에 끊긴 경우예요. 참고 파일을 넣으면 복구할 수 있어요."
        if "Invalid data" in err:
            return "파일 앞부분이 손상됐어요. 참고 파일을 넣고 시도해보세요."
        return (err.splitlines()[-1] if err else "원인을 알 수 없어요.")

    def say(self, t):
        self.log.appendPlainText(t)

    # ----- 진행 -----
    def start(self):
        if not self.src or not os.path.isfile(self.src):
            QMessageBox.information(self, "파일 복구", "고칠 파일을 먼저 골라주세요.")
            return
        ffmpeg = find_tool("ffmpeg")
        if not ffmpeg:
            QMessageBox.warning(self, "파일 복구", "ffmpeg 를 찾을 수 없어요.")
            return
        info, err = probe(self.src)
        work = self.src
        self.steps = []
        self.untrunc_candidates = []
        stem = os.path.splitext(self.src)[0]
        if not info:
            if not self.ref:
                QMessageBox.information(self, "파일 복구", "이 파일은 아예 열리지 않아서 참고 파일이 필요해요.\n\n같은 장비·같은 설정(해상도·프레임·코덱)으로 녹화한 정상 파일을 ‘참고 파일’에 넣어주세요.")
                return
            untrunc = find_tool("untrunc")
            if not untrunc:
                QMessageBox.warning(self, "파일 복구", "복구 도구(untrunc)가 이 앱에 들어 있지 않아요. 새 버전으로 업데이트해주세요.")
                return
            ext = os.path.splitext(self.src)[1]
            # untrunc 는 '원본이름.mp4_fixed.mp4' 로 저장함 (버전에 따라 '원본이름_fixed.mp4')
            self.untrunc_candidates = [self.src + "_fixed" + ext, stem + "_fixed" + ext]
            self.temp_files.extend(self.untrunc_candidates)
            self.steps.append(("인덱스 다시 만들기 (untrunc)", untrunc, [self.ref, self.src], None))
            work = "__UNTRUNC_OUT__"
        fps = frame_rate(info) or frame_rate(probe(self.ref)[0] if self.ref else None) or 30
        if self.reencode.isChecked():
            out = unique_path(stem + "_복구.mp4")
            if IS_MAC:
                venc = ["-c:v", "h264_videotoolbox", "-b:v", "20M", "-allow_sw", "1"]
            else:
                venc = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "17"]
            args = ["-hide_banner", "-y", "-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt",
                    "-i", work, "-map", "0:v:0", "-map", "0:a?", "-fps_mode", "cfr", "-r", str(fps)] + venc + [
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-af", "aresample=async=1000",
                    "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", out]
            self.steps.append(("다시 인코딩 (%sfps 고정)" % fps, ffmpeg, args, out))
        else:
            out = unique_path(stem + "_복구.mp4")
            args = ["-hide_banner", "-y", "-err_detect", "ignore_err", "-fflags", "+genpts+discardcorrupt",
                    "-i", work, "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-avoid_negative_ts", "make_zero",
                    "-movflags", "+faststart", "-progress", "pipe:1", "-nostats", out]
            self.steps.append(("다시 정리 (화질 그대로)", ffmpeg, args, out))
        self.final_out = out
        self.duration = float((info or {}).get("format", {}).get("duration") or 0)
        self.go.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.bar.setValue(0)
        self.run_next()

    def run_next(self):
        if not self.steps:
            self.finish(True)
            return
        title, prog, args, _out = self.steps.pop(0)
        if "__UNTRUNC_OUT__" in args:
            found = [c for c in getattr(self, "untrunc_candidates", []) if os.path.isfile(c)]
            if not found:
                self.say("✖ untrunc 결과 파일을 찾지 못했어요. 참고 파일이 같은 장비·같은 설정으로 녹화된 건지 확인해주세요.")
                self.finish(False)
                return
            args = [found[0] if a == "__UNTRUNC_OUT__" else a for a in args]
        self.say("▶ " + title)
        self.current_title = title
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(self.on_output)
        self.proc.finished.connect(self.on_finished)
        self.proc.start(prog, args)

    def on_output(self):
        text = bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        for line in text.splitlines():
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m and self.duration:
                sec = int(m.group(1)) / 1e6
                self.bar.setValue(min(1000, int(sec / self.duration * 1000)))
            elif line and not re.match(r"^\w+=", line):
                self.say("   " + line[:300])

    def on_finished(self, code, _status):
        if getattr(self, "stopped", False):
            self.say("중지했어요.")
            self.finish(False)
            return
        if code != 0:
            self.say("✖ %s 실패 (코드 %s)" % (self.current_title, code))
            self.finish(False)
            return
        self.run_next()

    def stop(self):
        self.stopped = True
        if self.proc:
            self.proc.kill()

    def finish(self, ok):
        self.stop_btn.setEnabled(False)
        self.go.setEnabled(True)
        self.stopped = False
        if ok:
            info, _ = probe(self.final_out)
            if info:
                d = float(info.get("format", {}).get("duration") or 0)
                self.bar.setValue(1000)
                self.say("✅ 복구 완료: %s (길이 %d분 %d초)" % (os.path.basename(self.final_out), d // 60, d % 60))
                for f in self.temp_files:
                    try:
                        if os.path.exists(f):
                            os.remove(f)
                    except OSError:
                        pass
                self.temp_files = []
                QMessageBox.information(self, "파일 복구", "복구했어요.\n%s\n\n프리미어에서 그래도 이상하면 ‘다시 인코딩까지 하기’를 체크하고 한 번 더 해보세요." % self.final_out)
                return
            self.say("✖ 결과 파일이 제대로 열리지 않아요.")
        QMessageBox.warning(self, "파일 복구", "복구하지 못했어요. 아래 기록을 확인해주세요.\n\n아예 안 열리는 파일이면 참고 파일을 넣고, 열리긴 하는데 이상하면 ‘다시 인코딩까지 하기’를 체크해보세요.")

    def closeEvent(self, e):
        if self.proc and self.proc.state() != QProcess.NotRunning:
            if QMessageBox.question(self, "파일 복구", "복구 중이에요. 중지하고 닫을까요?") != QMessageBox.Yes:
                e.ignore()
                return
            self.stop()
        e.accept()
