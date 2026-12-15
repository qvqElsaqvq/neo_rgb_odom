#!/usr/bin/env python3
"""RoboBaton Neo 本地调试服务器。仅监听 127.0.0.1，通过 ssh -L 访问；Python 3.8+，无第三方依赖。"""
import argparse
import bisect
import csv
import io
import json
import math
import re
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ASSETS = Path(__file__).resolve().parent
FRAME_PATH = re.compile(r"frames/frame_[0-9]{12,20}\.jpg\Z")
POSE_FIELDS = "seq,camera_t,host_mono_ns,px,py,pz,qx,qy,qz,qw,source_seq,stamp_ns".split(",")
FRAME_FIELDS = "seq,camera_t,file,source_width,source_height,source_seq,stamp_ns,host_mono_ns".split(",")
EXPORT_ROUTE = re.compile(r"/api/export/([0-9a-f]{32})/(frame|finish|cancel|status|download)\Z")


def finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def parse_time(row):
    """主机相对时间用于回放，设备纳秒时间保留整数精度。"""
    elapsed = float(row['camera_t'])
    if not math.isfinite(elapsed) or elapsed < 0 or int(row['seq']) < 1:
        raise ValueError("invalid sequence or timeline")
    return dict(seq=int(row['seq']), camera_t=elapsed, host_mono_ns=int(row['host_mono_ns']),
                source_seq=row['source_seq'], stamp_ns=row['stamp_ns'] or None,
                device_t=int(row['stamp_ns']) * 1e-9 if row['stamp_ns'] else None)


def parse_pose(row):
    """读取 Neo 的 IMU 世界位姿，保留 xyzw 分量顺序。"""
    result = parse_time(row)
    keys = ['px', 'py', 'pz', 'qx', 'qy', 'qz', 'qw']
    result.update({key: finite(row[key]) for key in keys})
    valid = all(result[k] is not None for k in keys)
    result['initialized'] = True
    result['pose_valid'] = valid and sum(result[k] ** 2 for k in keys[3:]) > 1e-24
    result['state_t'] = result['device_t']
    return result


def parse_frame(row):
    """只允许访问本次运行目录下的数字编号 JPEG。"""
    if not FRAME_PATH.fullmatch(row['file']):
        raise ValueError("invalid frame index")
    return dict(parse_time(row), file=row['file'], source_width=int(row['source_width']),
                source_height=int(row['source_height']))


class TailCSV:
    """只读取新追加的完整行，忽略尚未写完的最后一行，实时内存有上限。"""
    def __init__(self, path, fields, parser, capacity=10000):
        self.path, self.fields, self.parser = path, fields, parser
        self.rows = deque(maxlen=capacity)
        self.offset, self.pending, self.header = 0, b"", False
        self.invalid = 0
        self.total = 0
        self.first_t = None
        self.last_seq = 0
        self.last_t = -1

    def refresh(self):
        if not self.path.exists():
            return
        if self.path.stat().st_size < self.offset:
            raise ValueError("CSV was truncated; restart the debug server for the intended session")
        with self.path.open("rb") as file:
            file.seek(self.offset)
            while True:
                chunk = file.read(65536)
                if not chunk:
                    break
                self.offset += len(chunk)
                pieces = (self.pending + chunk).split(b"\n")
                self.pending = pieces.pop()
                if len(self.pending) > 65536:
                    raise ValueError("unexpectedly long CSV line")
                for raw in pieces:
                    if not raw.strip():
                        continue
                    values = next(csv.reader([raw.decode("utf-8")]))
                    if not self.header:
                        if values != self.fields:
                            raise ValueError("unexpected CSV header in " + self.path.name)
                        self.header = True
                        continue
                    try:
                        if len(values) != len(self.fields):
                            raise ValueError("incomplete CSV row")
                        row = self.parser(dict(zip(self.fields, values)))
                        if row["seq"] <= self.last_seq or row["camera_t"] < self.last_t:
                            raise ValueError("non-monotonic index")
                        self.last_seq, self.last_t = row["seq"], row["camera_t"]
                        self.rows.append(row)
                        self.total += 1
                        if self.first_t is None:
                            self.first_t = row["camera_t"]
                    except (ValueError, KeyError, TypeError, OverflowError):
                        self.invalid += 1


def json_file(path, fallback):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fallback


def resolve_session(data, latest=False):
    data = Path(data).expanduser().resolve()
    if latest:
        candidates = [p.parent for p in data.glob("run_*/meta.json") if p.is_file()]
        if not candidates:
            raise ValueError("no run_*/meta.json found; start the Neo recorder first")
        data = max(candidates, key=lambda p: (p.stat().st_mtime_ns, p.name))
    needs = ('meta.json', 'poses.csv', 'frames.csv')
    if not all((data / name).is_file() for name in needs):
        raise ValueError("请选择含 meta.json、poses.csv 和 frames.csv 的会话目录")
    return data


class Session:
    image_only = False
    def __init__(self, path, replay=False, max_replay_rows=1000000):
        self.path, self.replay = Path(path).resolve(), replay
        self.meta = json_file(self.path / "meta.json", {})
        if self.meta.get("schema") != 1 or self.meta.get("kind") != "neo":
            raise ValueError("unsupported recording schema")
        self.lock = threading.Lock()
        # 回放时在电脑加载完整记录，超上限明确报错，不悄悄截掉起飞段。
        capacity = max_replay_rows + 1 if replay else 10000
        self.poses = TailCSV(self.path / "poses.csv", POSE_FIELDS, parse_pose, capacity)
        self.frames = TailCSV(self.path / "frames.csv", FRAME_FIELDS, parse_frame, capacity if replay else 1)
        self.last_refresh = 0
        self.refresh(force=True)
        if replay:
            if self.poses.total > max_replay_rows or self.frames.total > max_replay_rows:
                raise ValueError("replay row limit exceeded; increase --max-replay-rows on a suitable host")
            self.all_poses, self.all_frames = list(self.poses.rows), list(self.frames.rows)
            self.pose_times = [p["camera_t"] for p in self.all_poses]
            self.frame_times = [f["camera_t"] for f in self.all_frames]
            if not self.all_poses and not self.all_frames:
                raise ValueError("session contains no complete samples")

    def refresh(self, force=False):
        now = time.monotonic()
        if force or (not self.replay and now - self.last_refresh >= 0.03):
            self.poses.refresh(); self.frames.refresh()
            self.last_refresh = now

    def info(self):
        self.refresh()
        streams = [stream for stream in (self.poses, self.frames) if stream.rows]
        return {"mode": "replay" if self.replay else "live", "session": self.path.name,
                "meta": self.meta, "start": min((s.first_t for s in streams), default=None),
                "end": max((s.rows[-1]["camera_t"] for s in streams), default=None),
                "poses": self.poses.total, "frames": self.frames.total,
                "invalid_rows": self.poses.invalid + self.frames.invalid,
                "status": json_file(self.path / "status.json", {}), "live_history_limit": 10000}

    def live(self, after=0, limit=2000):
        self.refresh()
        rows = [p for p in self.poses.rows if p["seq"] > after]
        latest = self.poses.rows[-1] if self.poses.rows else None
        age = max(0, (time.monotonic_ns() - latest["host_mono_ns"]) / 1e6) if latest else None
        return {"poses": rows[:limit], "has_more": len(rows) > limit,
                "history_limited": bool(self.poses.rows and after < self.poses.rows[0]["seq"] - 1),
                "latest_pose": latest, "frame": self.frames.rows[-1] if self.frames.rows else None,
                "packet_age_ms": age, "info": self.info()}

    def sample(self, timestamp):
        if not self.replay:
            raise ValueError("sample endpoint requires --replay")
        def floor_row(rows, times):
            index = bisect.bisect_right(times, timestamp) - 1
            return rows[index] if index >= 0 else None
        return {"pose": floor_row(self.all_poses, self.pose_times),
                "frame": floor_row(self.all_frames, self.frame_times), "time": timestamp}

    def trajectory(self):
        if not self.replay:
            raise ValueError("trajectory endpoint requires --replay")
        valid = [p for p in self.all_poses if p["pose_valid"]]
        stride = max(1, math.ceil(len(valid) / 20000))
        selected = valid[::stride]
        if valid and (not selected or selected[-1]["seq"] != valid[-1]["seq"]):
            selected.append(valid[-1])
        return {"points": [[p["camera_t"], p["px"], p["py"], p["pz"]] for p in selected],
                "stride": stride, "valid_pose_count": len(valid)}


def open_session(path, replay=False, max_replay_rows=1000000):
    return Session(path, replay, max_replay_rows)


class Handler(BaseHTTPRequestHandler):
    server_version = "Neo-Debug/1"
    def log_message(self, fmt, *args):
        pass

    def send_bytes(self, data, mime, code=200, immutable=False):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "private, max-age=86400, immutable" if immutable else "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, value, code=200):
        try:
            self.send_bytes(json.dumps(value, ensure_ascii=False, allow_nan=False).encode(), "application/json; charset=utf-8", code)
        except (BrokenPipeError, ConnectionResetError):
            pass  # 浏览器取消上传时连接已关闭，不把正常取消打印为服务器异常。

    def do_GET(self):
        try:
            split = urlsplit(self.path)
            path, query = unquote(split.path), parse_qs(split.query)
            session = self.server.session
            if path in ["/", "/viewer.js", "/video_export.js"]:
                root_html = "viewer.html"
                file = ASSETS / (root_html if path == "/" else path.lstrip("/"))
                self.send_bytes(file.read_bytes(), "text/html; charset=utf-8" if path == "/" else "text/javascript; charset=utf-8")
            elif path == "/api/export/capabilities":
                self.send_json(self.server.get_exports().capabilities())
            elif EXPORT_ROUTE.fullmatch(path):
                match = EXPORT_ROUTE.fullmatch(path)
                job = self.server.get_exports().get(match.group(1))
                if match.group(2) == "status":
                    self.send_json(job.status())
                elif match.group(2) == "download":
                    if job.status()["state"] != "done":
                        raise ValueError("video is not ready")
                    with job.output.open("rb") as file:
                        self.send_response(200)
                        self.send_header("Content-Type", "video/mp4")
                        self.send_header("Content-Length", str(job.output.stat().st_size))
                        self.send_header("Content-Disposition", 'attachment; filename="' + job.filename + '"')
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.end_headers()
                        while True:
                            chunk = file.read(1024 * 1024)
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                else:
                    raise ValueError("this export endpoint requires POST")
            elif path == "/api/info":
                with session.lock: result = session.info()
                self.send_json(result)
            elif path == "/api/live":
                after = int(query.get("after", ["0"])[0]); limit = int(query.get("limit", ["2000"])[0])
                if after < 0 or limit < 1 or limit > 2000: raise ValueError("invalid after or limit")
                with session.lock: result = session.live(after, limit)
                self.send_json(result)
            elif path == "/api/sample":
                timestamp = finite(query.get("t", [None])[0])
                if timestamp is None: raise ValueError("finite timestamp required")
                with session.lock: result = session.sample(timestamp)
                self.send_json(result)
            elif path == "/api/trajectory":
                with session.lock: result = session.trajectory()
                self.send_json(result)
            elif FRAME_PATH.fullmatch(path.lstrip("/")):
                if session.path is None:
                    raise FileNotFoundError("live-only mode has no files")
                target = (session.path / path.lstrip("/")).resolve()
                if target.parent != (session.path / "frames").resolve(): raise ValueError("invalid frame path")
                self.send_bytes(target.read_bytes(), "image/jpeg", immutable=True)
            else:
                self.send_json({"error": "not found"}, 404)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except FileNotFoundError:
            self.send_json({"error": "file not present; recording may be incomplete"}, 404)
        except (ValueError, KeyError) as exc:
            self.send_json({"error": str(exc)}, 400)
        except OSError as exc:
            self.send_json({"error": str(exc)}, 500)


    def do_POST(self):
        try:
            from video_export import MAX_FRAME_BYTES
            # 仅接收同源网页或本机程序提交，SSH 转发时按浏览器看到的 Host 判断。
            host = self.headers.get("Host", "")
            hostname = urlsplit("http://" + host).hostname
            origin = self.headers.get("Origin")
            if hostname not in ("127.0.0.1", "localhost") or (origin and origin != "http://" + host):
                self.send_json({"error": "same-origin localhost request required"}, 403)
                return
            path = urlsplit(self.path).path
            match = EXPORT_ROUTE.fullmatch(path)
            if path != "/api/export/start" and (not match or match.group(2) not in ("frame", "finish", "cancel")):
                self.send_json({"error": "not found"}, 404)
                return
            size = int(self.headers.get("Content-Length", "-1"))
            limit = MAX_FRAME_BYTES if match and match.group(2) == "frame" else 16384
            if size < 0 or size > limit:
                raise ValueError("invalid request body size")
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0]
            if content_type != ("image/png" if match and match.group(2) == "frame" else "application/json"):
                raise ValueError("unexpected Content-Type")
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError("incomplete request body")
            manager = self.server.get_exports()
            if path == "/api/export/start":
                result = manager.start(json.loads(body))
            else:
                job = manager.get(match.group(1))
                action = match.group(2)
                if action == "frame":
                    query = parse_qs(urlsplit(self.path).query)
                    index = int(query.get("index", ["-1"])[0])
                    timestamp = finite(query.get("t", [None])[0])
                    if timestamp is None:
                        raise ValueError("finite frame timestamp required")
                    result = job.accept_frame(index, timestamp, body)
                elif action == "finish":
                    result = job.finish()
                else:
                    job.cancel()
                    result = job.status()
            self.send_json(result)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except FileNotFoundError as exc:
            self.send_json({"error": str(exc)}, 404)
        except (ValueError, KeyError, TypeError, OverflowError) as exc:
            self.send_json({"error": str(exc)}, 400)
        except OSError as exc:
            self.send_json({"error": str(exc)}, 500)


class DebugHTTPServer(ThreadingHTTPServer):
    def __init__(self, address, handler):
        super().__init__(address, handler)
        self.exports = None
        self.export_lock = threading.Lock()

    def get_exports(self):
        with self.export_lock:
            if self.exports is None:
                from video_export import ExportManager
                self.exports = ExportManager(self.session)
            return self.exports

    def server_close(self):
        with self.export_lock:
            if self.exports is not None:
                self.exports.close()
                self.exports = None
        super().server_close()


def make_server(session, port=8765):
    server = DebugHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.session = session
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", required=True, help="session directory, or runs root with --latest")
    parser.add_argument("--latest", action="store_true", help="select the latest run once at startup")
    parser.add_argument("--replay", action="store_true", help="load completed recording for timeline playback")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--max-replay-rows", type=int, default=1000000)
    args = parser.parse_args()
    try:
        if args.max_replay_rows < 1 or not 0 < args.port < 65536: raise ValueError("invalid limit or port")
        session = open_session(resolve_session(args.data, args.latest), args.replay, args.max_replay_rows)
        server = make_server(session, args.port)
    except (OSError, ValueError) as exc:
        parser.exit(2, "Error: " + str(exc) + "\n")
    print("Session:", session.path, flush=True)
    print("Mode:", "REPLAY" if args.replay else "LIVE", flush=True)
    print("Open http://127.0.0.1:%d  (from another computer use ssh -L)" % args.port, flush=True)
    try:
        server.serve_forever(poll_interval=0.25)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
