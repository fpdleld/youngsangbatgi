"""미리보기 창: 영상을 보면서 구간(시작·끝)을 프레임 단위로 고르기."""
import json

from PySide6.QtCore import QThread, Qt, QTimer, QUrl, Signal
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSlider, QVBoxLayout,
)

from common import base_ytdlp_args, fmt_time, run_ytdlp_capture

PREVIEW_QUALITIES = ["480p", "720p", "1080p"]


def pick_streams(info, max_h):
    """미리보기용 스트림 고르기 → (영상 url, 소리 url 또는 None, fps)."""
    fmts = [f for f in info.get("formats") or [] if f.get("url")]
    ok_proto = ("https", "http", "m3u8", "m3u8_native")

    def h(f):
        return f.get("height") or 0

    def good(f):
        return f.get("protocol") in ok_proto and h(f) <= max_h

    muxed = [f for f in fmts if good(f) and f.get("vcodec") not in (None, "none") and f.get("acodec") not in (None, "none")]
    vonly = [f for f in fmts if good(f) and f.get("vcodec") not in (None, "none") and f.get("acodec") in (None, "none")]
    aonly = [f for f in fmts if f.get("protocol") in ok_proto and f.get("vcodec") in (None, "none") and f.get("acodec") not in (None, "none")]

    def vkey(f):
        return (h(f), str(f.get("vcodec", "")).startswith("avc"), f.get("tbr") or 0)

    best_m = max(muxed, key=vkey) if muxed else None
    best_v = max(vonly, key=vkey) if vonly else None
    if best_m and (not best_v or h(best_m) >= h(best_v)):
        return best_m["url"], None, best_m.get("fps") or 30
    if best_v:
        a = max(aonly, key=lambda f: (str(f.get("acodec", "")).startswith("mp4a"), f.get("abr") or 0)) if aonly else None
        return best_v["url"], (a["url"] if a else None), best_v.get("fps") or 30
    if info.get("url"):
        return info["url"], None, info.get("fps") or 30
    return None, None, 30


class InfoLoader(QThread):
    done = Signal(dict)
    failed = Signal(str)

    def __init__(self, url, extra):
        super().__init__()
        self.url, self.extra = url, extra

    def run(self):
        out, log, code = run_ytdlp_capture(["-J", "--no-playlist", "--no-warnings"] + base_ytdlp_args() + self.extra + [self.url])
        try:
            self.done.emit(json.loads(out))
        except Exception:
            err = [l for l in log.splitlines() if "ERROR" in l]
            self.failed.emit(err[-1] if err else "영상 정보를 가져오지 못했어요.")


class PreviewDialog(QDialog):
    def __init__(self, parent, url, login_extra, start=None, end=None, precise=True, quality="720p"):
        super().__init__(parent)
        self.setWindowTitle("미리보기로 구간 고르기")
        self.resize(1000, 700)
        self.url, self.extra = url, login_extra
        self.fps, self.duration = 30.0, 0
        self.start_ms = start
        self.end_ms = end
        self.loop_end = None
        self.info = None
        self.result_text = None

        v = QVBoxLayout(self)
        top = QHBoxLayout()
        self.status = QLabel("영상 정보를 불러오는 중…")
        top.addWidget(self.status, 1)
        top.addWidget(QLabel("미리보기 화질"))
        self.qbox = QComboBox()
        self.qbox.addItems(PREVIEW_QUALITIES)
        self.qbox.setCurrentText(quality)
        self.qbox.setFocusPolicy(Qt.NoFocus)
        self.qbox.currentTextChanged.connect(self.reload_streams)
        top.addWidget(self.qbox)
        v.addLayout(top)

        self.video = QVideoWidget()
        self.video.setMinimumHeight(360)
        v.addWidget(self.video, 1)

        self.slider = QSlider(Qt.Horizontal)
        self.slider.setFocusPolicy(Qt.NoFocus)
        self.slider.sliderMoved.connect(self.seek)
        v.addWidget(self.slider)

        tl = QHBoxLayout()
        self.time_label = QLabel("0:00:00.000 / 0:00:00")
        tl.addWidget(self.time_label)
        tl.addStretch()
        self.sel_label = QLabel()
        tl.addWidget(self.sel_label)
        v.addLayout(tl)

        ctl = QHBoxLayout()

        def btn(text, tip, fn):
            b = QPushButton(text)
            b.setToolTip(tip)
            b.setFocusPolicy(Qt.NoFocus)
            b.clicked.connect(fn)
            ctl.addWidget(b)
            return b

        btn("⏪ 1초", "Shift + ←", lambda: self.step_ms(-1000))
        btn("◀ 1프레임", "←", lambda: self.step_frames(-1))
        self.play_btn = btn("▶ 재생", "Space", self.toggle_play)
        btn("1프레임 ▶", "→", lambda: self.step_frames(1))
        btn("1초 ⏩", "Shift + →", lambda: self.step_ms(1000))
        ctl.addSpacing(16)
        btn("[ 시작 지정 (I)", "I", self.mark_in)
        btn("끝 지정 (O) ]", "O", self.mark_out)
        btn("구간 재생", "고른 구간만 다시 보기", self.play_selection)
        v.addLayout(ctl)

        bottom = QHBoxLayout()
        self.precise = QCheckBox("정확하게 자르기 (프레임 단위로 정확, 다시 인코딩해서 느림)")
        self.precise.setChecked(precise)
        self.precise.setFocusPolicy(Qt.NoFocus)
        bottom.addWidget(self.precise)
        bottom.addStretch()
        cancel, ok = QPushButton("취소"), QPushButton("이 구간으로 받기")
        for b in (cancel, ok):
            b.setFocusPolicy(Qt.NoFocus)
        cancel.clicked.connect(self.reject)
        ok.clicked.connect(self.apply)
        bottom.addWidget(cancel)
        bottom.addWidget(ok)
        v.addLayout(bottom)
        v.addWidget(QLabel("키보드: Space 재생/멈춤 · ← → 1프레임 · Shift+← → 1초 · I 시작 · O 끝"))

        self.player = QMediaPlayer(self)
        self.audio_out = QAudioOutput(self)
        self.player.setVideoOutput(self.video)
        self.aplayer = None
        self.player.positionChanged.connect(self.on_pos)
        self.player.durationChanged.connect(self.on_dur)
        self.player.playbackStateChanged.connect(self.on_state)
        self.player.errorOccurred.connect(lambda e, s: self.status.setText("재생 오류: " + s))

        self.update_sel()
        self.loader = InfoLoader(url, login_extra)
        self.loader.done.connect(self.on_info)
        self.loader.failed.connect(self.on_fail)
        self.loader.start()

    # ----- 불러오기 -----
    def on_info(self, info):
        self.info = info
        self.duration = float(info.get("duration") or 0)
        self.status.setText(info.get("title", ""))
        self.reload_streams()

    def on_fail(self, msg):
        self.status.setText("불러오기 실패")
        QMessageBox.warning(self, "미리보기", msg + "\n\n멤버십 영상이면 ‘멤버십·연령제한 영상’ 체크와 로그인 방법을 확인하세요.")

    def reload_streams(self, *_):
        if not self.info:
            return
        pos = self.player.position()
        max_h = int(self.qbox.currentText().rstrip("p"))
        vurl, aurl, fps = pick_streams(self.info, max_h)
        if not vurl:
            self.status.setText("미리보기할 수 있는 형식이 없어요")
            return
        self.fps = float(fps or 30)
        self.player.stop()
        if self.aplayer:
            self.aplayer.stop()
            self.aplayer.deleteLater()
            self.aplayer = None
        if aurl:
            self.player.setAudioOutput(None)
            self.aplayer = QMediaPlayer(self)
            self.aplayer.setAudioOutput(self.audio_out)
            self.aplayer.setSource(QUrl(aurl))
        else:
            self.player.setAudioOutput(self.audio_out)
        self.player.setSource(QUrl(vurl))
        self.player.setPosition(pos)
        if self.aplayer:
            self.aplayer.setPosition(pos)
        self.player.pause()
        if self.aplayer:
            self.aplayer.pause()
        self.status.setText("%s  ·  %s, %.0ffps" % (self.info.get("title", ""), self.qbox.currentText(), self.fps))

    # ----- 재생 제어 -----
    def frame_ms(self):
        return 1000.0 / (self.fps or 30)

    def seek(self, ms):
        ms = max(0, min(int(ms), self.player.duration() or int(self.duration * 1000)))
        self.player.setPosition(ms)
        if self.aplayer:
            self.aplayer.setPosition(ms)

    def step_ms(self, d):
        self.pause()
        self.seek(self.player.position() + d)

    def step_frames(self, n):
        self.pause()
        self.seek(self.player.position() + round(n * self.frame_ms()))

    def pause(self):
        self.player.pause()
        if self.aplayer:
            self.aplayer.pause()

    def toggle_play(self):
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.pause()
        else:
            self.loop_end = None
            if self.aplayer:
                self.aplayer.setPosition(self.player.position())
                self.aplayer.play()
            self.player.play()

    def play_selection(self):
        if self.start_ms is None or self.end_ms is None:
            QMessageBox.information(self, "미리보기", "시작(I)과 끝(O)을 먼저 지정해주세요.")
            return
        self.seek(self.start_ms)
        self.loop_end = self.end_ms
        if self.aplayer:
            self.aplayer.play()
        self.player.play()

    def on_pos(self, ms):
        if not self.slider.isSliderDown():
            self.slider.setValue(ms)
        total = (self.player.duration() or self.duration * 1000) / 1000.0
        self.time_label.setText("%s / %s" % (fmt_time(ms / 1000.0), fmt_time(total, ms=False)))
        if self.loop_end is not None and ms >= self.loop_end:
            self.loop_end = None
            self.pause()
        if self.aplayer and self.player.playbackState() == QMediaPlayer.PlayingState:
            if abs(self.aplayer.position() - ms) > 250:
                self.aplayer.setPosition(ms)

    def on_dur(self, d):
        self.slider.setRange(0, d)

    def on_state(self, st):
        self.play_btn.setText("❚❚ 멈춤" if st == QMediaPlayer.PlayingState else "▶ 재생")

    # ----- 구간 -----
    def mark_in(self):
        self.start_ms = self.player.position()
        if self.end_ms is not None and self.end_ms <= self.start_ms:
            self.end_ms = None
        self.update_sel()

    def mark_out(self):
        self.end_ms = self.player.position()
        if self.start_ms is not None and self.end_ms <= self.start_ms:
            QMessageBox.information(self, "미리보기", "끝은 시작보다 뒤여야 해요.")
            self.end_ms = None
        self.update_sel()

    def update_sel(self):
        s = fmt_time(self.start_ms / 1000.0) if self.start_ms is not None else "—"
        e = fmt_time(self.end_ms / 1000.0) if self.end_ms is not None else "—"
        extra = ""
        if self.start_ms is not None and self.end_ms is not None:
            extra = "  (길이 %s)" % fmt_time((self.end_ms - self.start_ms) / 1000.0)
        self.sel_label.setText("구간: %s → %s%s" % (s, e, extra))

    def apply(self):
        if self.start_ms is None and self.end_ms is None:
            QMessageBox.information(self, "미리보기", "시작(I)이나 끝(O)을 지정해주세요.")
            return
        s = fmt_time((self.start_ms or 0) / 1000.0)
        e = fmt_time(self.end_ms / 1000.0) if self.end_ms is not None else "끝"
        self.result_text = "%s-%s" % (s, e)
        self.accept()

    def keyPressEvent(self, ev):
        k, shift = ev.key(), bool(ev.modifiers() & Qt.ShiftModifier)
        if k == Qt.Key_Space:
            self.toggle_play()
        elif k == Qt.Key_Left:
            self.step_ms(-1000) if shift else self.step_frames(-1)
        elif k == Qt.Key_Right:
            self.step_ms(1000) if shift else self.step_frames(1)
        elif k == Qt.Key_I:
            self.mark_in()
        elif k == Qt.Key_O:
            self.mark_out()
        elif k == Qt.Key_Escape:
            self.reject()
        else:
            super().keyPressEvent(ev)

    def done(self, r):
        self.player.stop()
        if self.aplayer:
            self.aplayer.stop()
        super().done(r)
