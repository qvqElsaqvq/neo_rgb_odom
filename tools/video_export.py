#!/usr/bin/env python3
"""离线网页视频导出：浏览器绘制合成帧，电脑本地 FFmpeg 编码 MP4。Python 3.8+。"""
import math
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

MAX_FRAME_BYTES = 16 * 1024 * 1024
MAX_EXPORT_FRAMES = 54000
RESOLUTIONS = {(1280, 720), (1600, 900), (1920, 1080)}
JOB_ID = re.compile(r"[0-9a-f]{32}\Z")


def finite_number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(name + " must be finite")
    return value


def validate_options(value, session):
    if not isinstance(value, dict):
        raise ValueError("export settings must be an object")
    if not session.replay or session.image_only:
        raise ValueError("video export requires an offline VIO replay session")
    info = session.info()
    lo, hi = info["start"], info["end"]
    start = finite_number(value.get("start"), "start")
    end = finite_number(value.get("end"), "end")
    fps = finite_number(value.get("fps", 25), "fps")
    speed = finite_number(value.get("speed", 1), "speed")
    width = finite_number(value.get("width", 1600), "width")
    height = finite_number(value.get("height", 900), "height")
    if lo is None or hi is None or start < 0 or start < lo - 1 or end > hi + 1e-6:
        raise ValueError("export range is outside this recording")
    start, end = max(lo, start), min(hi, end)
    if end <= start:
        raise ValueError("end must be after start")
    if fps not in (10, 15, 20, 25, 30) or speed not in (0.25, 0.5, 1, 2, 4):
        raise ValueError("unsupported FPS or playback speed")
    if (width, height) not in RESOLUTIONS:
        raise ValueError("unsupported video resolution")
    count = max(1, int(math.ceil((end - start) * fps / speed - 1e-9))) + 1
    if count > MAX_EXPORT_FRAMES:
        raise ValueError("export exceeds 54000 frames; select a shorter interval or faster playback speed")
    return {"start": start, "end": end, "fps": int(fps), "speed": speed,
            "width": int(width), "height": int(height), "frame_count": count,
            "video_duration": count / fps}


def png_size(data):
    if (len(data) < 33 or len(data) > MAX_FRAME_BYTES or
            data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR"):
        raise ValueError("expected a PNG frame of at most 16 MiB")
    return struct.unpack(">II", data[16:24])


class ExportJob:
    def __init__(self, root, executable, options, session_name):
        self.id = uuid.uuid4().hex
        self.options = options
        self.directory = Path(root) / self.id
        self.directory.mkdir()
        name = re.sub(r"[^A-Za-z0-9_.-]", "_", session_name)[:100]
        self.filename = "%s_%0.3f-%0.3fs_%sx.mp4" % (name, options["start"], options["end"], options["speed"])
        self.output = self.directory / self.filename
        self.partial = self.directory / "encoding.partial.mp4"
        self.progress = self.directory / "encoding.progress"
        self.log = (self.directory / "ffmpeg.log").open("wb")
        self.lock = threading.RLock()
        self.frame_lock = threading.RLock()
        self.state, self.received, self.error = "running", 0, ""
        self.last_activity = time.monotonic()
        command = [executable, "-hide_banner", "-loglevel", "error", "-nostdin", "-y",
                   "-f", "image2pipe", "-framerate", str(options["fps"]), "-vcodec", "png", "-i", "pipe:0",
                   "-an", "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-crf", "20",
                   "-pix_fmt", "yuv420p", "-movflags", "+faststart", "-progress", str(self.progress),
                   "-fs", str(1024 * 1024 * 1024), str(self.partial)]
        try:
            self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=self.log)
        except BaseException:
            self.log.close()
            raise

    def time_for_frame(self, index):
        return min(self.options["end"], self.options["start"] + index * self.options["speed"] / self.options["fps"])

    def status(self):
        with self.lock:
            return {"id": self.id, "state": self.state, "received": self.received,
                    "error": self.error, "options": dict(self.options), "file_name": self.filename,
                    "download_url": "/api/export/%s/download" % self.id if self.state == "done" else None,
                    "bytes": self.output.stat().st_size if self.state == "done" and self.output.exists() else 0}

    def _error_log(self):
        try:
            self.log.flush()
            return (self.directory / "ffmpeg.log").read_text(errors="replace")[-2000:].strip()
        except (OSError, ValueError):
            return ""

    def accept_frame(self, index, timestamp, data):
        if png_size(data) != (self.options["width"], self.options["height"]):
            raise ValueError("PNG dimensions do not match export settings")
        with self.frame_lock:
            with self.lock:
                if self.state != "running":
                    raise ValueError("export is not running")
                if index != self.received or index >= self.options["frame_count"]:
                    raise ValueError("unexpected frame index; frames must be uploaded sequentially")
                if not math.isfinite(timestamp) or abs(timestamp - self.time_for_frame(index)) > 1e-6:
                    raise ValueError("frame timestamp does not match the fixed export timeline")
                self.last_activity = time.monotonic()
            try:
                self.process.stdin.write(data)
                self.process.stdin.flush()
            except (OSError, ValueError) as exc:
                with self.lock:
                    if self.state != "cancelled":
                        self.state, self.error = "error", self._error_log() or str(exc)
                self.cancel(failed=True)
                raise ValueError("FFmpeg stopped: " + self.error)
            with self.lock:
                if self.state != "running":
                    raise ValueError("export was cancelled")
                self.received += 1
                self.last_activity = time.monotonic()
            return self.status()

    def finish(self):
        with self.frame_lock:
            with self.lock:
                if self.state != "running" or self.received != self.options["frame_count"]:
                    raise ValueError("export is incomplete or no longer running")
                self.state = "encoding"
                self.last_activity = time.monotonic()
            try:
                self.process.stdin.close()
                code = self.process.wait(timeout=120)
                with self.lock:
                    if self.state == "cancelled":
                        raise ValueError("export cancelled")
                    if code != 0 or not self.partial.is_file() or self.partial.stat().st_size == 0:
                        raise ValueError(self._error_log() or "FFmpeg did not produce a video")
                    counts = [int(line.split("=", 1)[1]) for line in self.progress.read_text().splitlines()
                              if line.startswith("frame=")]
                    if not counts or counts[-1] != self.options["frame_count"]:
                        raise ValueError("FFmpeg encoded frame count differs from the export plan")
                    if self.partial.stat().st_size >= 1024 * 1024 * 1024:
                        raise ValueError("video exceeded the 1 GiB export limit; select a shorter interval")
                    self.partial.replace(self.output)
                    self.state = "done"
                    self.last_activity = time.monotonic()
                self.log.close()
            except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
                with self.lock:
                    if self.state != "cancelled":
                        self.state, self.error = "error", str(exc)
                self.cancel(failed=True)
                raise ValueError("video encoding failed: " + str(exc))
            return self.status()

    def cancel(self, failed=False):
        with self.lock:
            if self.state == "done":
                return
            if not failed:
                self.state = "cancelled"
        if self.process.poll() is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=3)
        # 进程退出会解除正在写入的管道；先停止进程，再关闭 stdin。
        with self.frame_lock:
            try:
                self.process.stdin.close()
            except (OSError, ValueError):
                pass
            self.log.close()
        try:
            self.partial.unlink(missing_ok=True)
        except TypeError:  # Python 3.8
            if self.partial.exists():
                self.partial.unlink()


class ExportManager:
    def __init__(self, session, executable=None, idle_timeout=300):
        self.session = session
        self.executable = executable if executable is not None else shutil.which("ffmpeg")
        self.idle_timeout = idle_timeout
        self.lock = threading.RLock()
        self.jobs = {}
        self._capabilities = None
        self.root = tempfile.TemporaryDirectory(prefix="neo_video_")
        self.stop = threading.Event()
        self.watchdog = threading.Thread(target=self._watch, name="video-export-watchdog", daemon=True)
        self.watchdog.start()

    def capabilities(self):
        if not self.session.replay or self.session.image_only:
            return {"available": False, "error": "仅支持离线的轨迹＋图像回放导出。"}
        with self.lock:
            if self._capabilities is None:
                error = ""
                if not self.executable:
                    error = "电脑缺少 FFmpeg，请安装：sudo apt install ffmpeg，然后重启查看服务。"
                else:
                    try:
                        result = subprocess.run([self.executable, "-hide_banner", "-encoders"],
                                                capture_output=True, text=True, timeout=8)
                        available = result.returncode == 0 and any(
                            len(line.split()) > 1 and line.split()[1] == "libx264" for line in result.stdout.splitlines())
                        if not available:
                            error = "FFmpeg 不包含 libx264 编码器，请安装支持 H.264 的 FFmpeg。"
                    except (OSError, subprocess.TimeoutExpired) as exc:
                        error = "无法运行 FFmpeg：" + str(exc)
                self._capabilities = {"available": not error, "error": error, "format": "mp4 / H.264",
                                      "max_frames": MAX_EXPORT_FRAMES, "max_frame_bytes": MAX_FRAME_BYTES}
            return dict(self._capabilities)

    def start(self, value):
        options = validate_options(value, self.session)
        capabilities = self.capabilities()
        if not capabilities["available"]:
            raise ValueError(capabilities["error"])
        with self.lock:
            if any(j.state in ("running", "encoding") for j in self.jobs.values()):
                raise ValueError("已有视频正在导出，请等待完成或取消后再试。")
            # 临时保留最近两次输出；会话原始数据从不改写。
            while len(self.jobs) >= 2:
                oldest = next(iter(self.jobs))
                job = self.jobs.pop(oldest)
                job.cancel()
                shutil.rmtree(job.directory, ignore_errors=True)
            job = ExportJob(self.root.name, self.executable, options, self.session.path.name)
            self.jobs[job.id] = job
            return job.status()

    def get(self, job_id):
        if not JOB_ID.fullmatch(job_id):
            raise ValueError("invalid export id")
        with self.lock:
            if job_id not in self.jobs:
                raise FileNotFoundError("export expired or does not exist")
            return self.jobs[job_id]

    def _watch(self):
        while not self.stop.wait(10):
            with self.lock:
                stale = [j for j in self.jobs.values() if j.state in ("running", "encoding") and
                         time.monotonic() - j.last_activity > self.idle_timeout]
            for job in stale:
                job.cancel()

    def close(self):
        self.stop.set()
        self.watchdog.join()
        with self.lock:
            for job in self.jobs.values():
                job.cancel()
            self.jobs.clear()
        self.root.cleanup()
