"""CI 확인용: 정상 mp4 → moov 잘라낸 파일 → untrunc 로 복구되는지 시험."""
import os, struct, subprocess, sys

bin_dir = sys.argv[1]
ext = ".exe" if os.name == "nt" else ""
ff = os.path.join(bin_dir, "ffmpeg" + ext)
un = os.path.join(bin_dir, "untrunc" + ext)
if not os.path.isfile(un):
    un = os.path.join(bin_dir, "untrunc", "untrunc" + ext)
if not os.path.exists(un):
    print("untrunc 없음 — 건너뜀"); sys.exit(0)
for name in ("ref.mp4", "src.mp4"):
    subprocess.run([ff, "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=1280x720:rate=60",
                    "-f", "lavfi", "-i", "sine", "-t", "10", "-c:v", "libx264", "-preset", "ultrafast",
                    "-c:a", "aac", name], check=True)
data = open("src.mp4", "rb").read()
pos, keep = 0, bytearray()
while pos + 8 <= len(data):
    size, typ = struct.unpack(">I4s", data[pos:pos + 8])
    if size == 1:
        size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
    if typ != b"moov":
        keep += data[pos:pos + size]
    pos += size
open("broken.mp4", "wb").write(keep)
r = subprocess.run([un, "ref.mp4", "broken.mp4"], capture_output=True, text=True)
print("untrunc 종료 코드:", r.returncode)
print(r.stdout[-1500:], r.stderr[-1500:])
out = [f for f in os.listdir(".") if f.startswith("broken") and "fixed" in f]
print("결과:", out)
if not out:
    sys.exit(1)
probe = subprocess.run([ff, "-v", "error", "-i", out[0], "-f", "null", "-"], capture_output=True, text=True)
print("디코드 확인:", "OK" if probe.returncode == 0 else probe.stderr[-500:])
sys.exit(probe.returncode)
