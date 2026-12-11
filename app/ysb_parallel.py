"""yt-dlp 용 동시 다운로드기 (통째 파일 http/https 전용).

- 파일을 CHUNK 크기 조각으로 나눠 WORKERS 개를 동시에 받음 (Range 요청)
- 디스크에는 앞에서부터 순서대로만 이어 씀 → 외장 디스크(exFAT)에서도 빈 공간 채우기 없음
- .part 파일 크기 = 받은 만큼이라 중간에 멈춰도 그 자리부터 이어 받음
- 조각마다 여러 번 다시 시도, 끝나면 전체 크기 확인 후 완료
- 서버가 Range 를 지원하지 않거나 크기를 모르면 yt-dlp 기본 방식으로 받음
"""
import os
import queue
import threading
import time

from yt_dlp.downloader import http as _http_mod
from yt_dlp.downloader.common import FileDownloader
from yt_dlp.networking import Request

CHUNK = 8 * 1024 * 1024
WORKERS = 8
MIN_SIZE = 32 * 1024 * 1024
RETRIES = 12


class _Fallback(Exception):
    pass


class ParallelHttpFD(FileDownloader):
    def real_download(self, filename, info_dict):
        try:
            return self._parallel(filename, info_dict)
        except _Fallback:
            return _http_mod.HttpFD(self.ydl, self.params).real_download(filename, info_dict)

    # ------------------------------------------------------------------
    def _open(self, url, headers, start, end):
        h = dict(headers)
        h["Range"] = "bytes=%d-%d" % (start, end)
        return self.ydl.urlopen(Request(url, headers=h))

    def _probe_size(self, url, headers):
        try:
            r = self._open(url, headers, 0, 0)
        except Exception:
            raise _Fallback()
        try:
            status = getattr(r, "status", None) or r.getcode()
            cr = r.headers.get("Content-Range", "")
            r.read()
        finally:
            r.close()
        if status != 206 or "/" not in cr:
            raise _Fallback()
        total = cr.rsplit("/", 1)[1].strip()
        if not total.isdigit():
            raise _Fallback()
        return int(total)

    def _parallel(self, filename, info_dict):
        url = info_dict["url"]
        headers = dict(info_dict.get("http_headers") or {})
        tmpfilename = self.temp_name(filename)

        if self.params.get("continuedl", True) is False and os.path.exists(tmpfilename):
            os.remove(tmpfilename)
        if os.path.exists(filename) and not self.params.get("overwrites"):
            self.report_file_already_downloaded(filename)
            self._hook_progress({"filename": filename, "status": "finished",
                                 "total_bytes": os.path.getsize(filename)}, info_dict)
            return True

        total = self._probe_size(url, headers)
        if total < MIN_SIZE:
            raise _Fallback()

        have = os.path.getsize(tmpfilename) if os.path.exists(tmpfilename) else 0
        if have > total:
            have = 0
            open(tmpfilename, "wb").close()
        if have:
            self.to_screen("[download] 이어 받기: %.1f%% 지점부터" % (have * 100.0 / total))

        n_chunks = (total - have + CHUNK - 1) // CHUNK
        chunks = [(i, have + i * CHUNK, min(total, have + (i + 1) * CHUNK) - 1) for i in range(n_chunks)]
        results = {}
        cond = threading.Condition()
        todo = queue.Queue()
        for c in chunks:
            todo.put(c)
        stop = threading.Event()
        errors = []
        window = WORKERS * 3  # 메모리에 들고 있을 최대 조각 수
        next_write = [0]
        progress = {"bytes": have}

        def worker():
            while not stop.is_set():
                try:
                    i, a, b = todo.get_nowait()
                except queue.Empty:
                    return
                with cond:
                    while i >= next_write[0] + window and not stop.is_set():
                        cond.wait(0.5)
                if stop.is_set():
                    return
                data = None
                for attempt in range(RETRIES):
                    try:
                        r = self._open(url, headers, a, b)
                        try:
                            buf = bytearray()
                            while True:
                                piece = r.read(256 * 1024)
                                if not piece:
                                    break
                                buf += piece
                                with cond:
                                    progress["bytes"] += len(piece)
                        finally:
                            r.close()
                        if len(buf) != b - a + 1:
                            with cond:
                                progress["bytes"] -= len(buf)
                            raise IOError("조각 크기가 맞지 않음 (%d/%d)" % (len(buf), b - a + 1))
                        data = bytes(buf)
                        break
                    except Exception as e:  # noqa
                        if stop.is_set():
                            return
                        if attempt == RETRIES - 1:
                            errors.append("조각 %d 받기 실패: %s" % (i, e))
                            stop.set()
                            with cond:
                                cond.notify_all()
                            return
                        time.sleep(min(60, 3 * (attempt + 1)))
                with cond:
                    results[i] = data
                    cond.notify_all()

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(min(WORKERS, n_chunks))]
        for t in threads:
            t.start()

        start_time, last_hook = time.time(), 0
        start_bytes = have
        written = have
        with open(tmpfilename, "ab") as f:
            while next_write[0] < n_chunks:
                with cond:
                    while next_write[0] not in results and not stop.is_set():
                        cond.wait(0.5)
                        now = time.time()
                        if now - last_hook > 0.5:
                            last_hook = now
                            self._report(filename, tmpfilename, info_dict, progress["bytes"], total,
                                         start_bytes, start_time)
                    if stop.is_set() and next_write[0] not in results:
                        break
                    data = results.pop(next_write[0])
                f.write(data)
                written += len(data)
                with cond:
                    next_write[0] += 1
                    cond.notify_all()
                now = time.time()
                if now - last_hook > 0.5:
                    last_hook = now
                    self._report(filename, tmpfilename, info_dict, progress["bytes"], total, start_bytes, start_time)
            f.flush()
            os.fsync(f.fileno())

        stop.set()
        if errors or written != total:
            self.report_error("동시 다운로드 실패 (받은 부분은 남아 있어서 다시 받으면 이어 받아요): " +
                              ("; ".join(errors[:3]) or "크기 불일치 %d/%d" % (written, total)))
            return False
        if os.path.getsize(tmpfilename) != total:
            self.report_error("파일 크기가 맞지 않아요. 다시 받아주세요.")
            return False
        self.try_rename(tmpfilename, filename)
        elapsed = time.time() - start_time
        self._hook_progress({"downloaded_bytes": total, "total_bytes": total, "filename": filename,
                             "status": "finished", "elapsed": elapsed}, info_dict)
        return True

    def _report(self, filename, tmpfilename, info_dict, done, total, start_bytes, start_time):
        elapsed = max(0.001, time.time() - start_time)
        speed = (done - start_bytes) / elapsed
        eta = (total - done) / speed if speed > 0 else None
        self._hook_progress({"status": "downloading", "downloaded_bytes": min(done, total), "total_bytes": total,
                             "filename": filename, "tmpfilename": tmpfilename, "speed": speed, "eta": eta,
                             "elapsed": elapsed}, info_dict)


def install():
    """yt-dlp 가 http/https 통째 파일을 받을 때 동시 다운로드기를 쓰게 함."""
    import yt_dlp.downloader as dl

    orig = dl.get_suitable_downloader

    def patched(info_dict, *args, **kwargs):
        d = orig(info_dict, *args, **kwargs)
        params = args[0] if args else kwargs.get("params", {}) or {}
        proto = kwargs.get("protocol") or info_dict.get("protocol") or ""
        to_stdout = kwargs.get("to_stdout", False)
        if d is _http_mod.HttpFD and proto in ("http", "https") and not to_stdout \
                and not params.get("external_downloader"):
            return ParallelHttpFD
        return d

    dl.get_suitable_downloader = patched
    import sys
    m = sys.modules.get("yt_dlp.YoutubeDL")
    if m is not None and hasattr(m, "get_suitable_downloader"):
        m.get_suitable_downloader = patched
