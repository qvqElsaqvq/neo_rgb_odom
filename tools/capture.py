#!/usr/bin/env python3
"""启动接收进程、板端视频封装和只监听本机的实时查看服务。"""
import argparse
import os
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from avi import record_video
from remote_debug import make_server, open_session

BASE = Path(__file__).resolve().parents[1]


def main():
    """每次运行创建新目录，转发结束信号并等待最后一帧写盘。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, default=Path.home() / 'neo_debug_runs')
    parser.add_argument('--config', type=Path, default=BASE / 'config/neo.yaml')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--no-video', action='store_true', help='仅保存 JPEG 和位姿')
    parser.add_argument('--no-web', action='store_true', help='关闭实时查看服务')
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error('端口应为 1 到 65535')
    root = args.data.expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    name = datetime.now(timezone.utc).strftime('run_%Y%m%dT%H%M%S_%fZ')
    session = root / name
    print('Session:', session, flush=True)
    env = os.environ.copy()
    if (BASE / 'lib').is_dir():
        env['LD_LIBRARY_PATH'] = str(BASE / 'lib')
    binary = BASE / 'neo_rgb_odom'
    if not binary.is_file():
        binary = BASE / 'build/neo_rgb_odom'
    if not binary.is_file():
        parser.error('找不到接收程序，请先编译或部署')
    command = [binary, args.config, '--record', session]
    process = subprocess.Popen(command, env=env, start_new_session=True)

    def stop(signum, frame):
        """让 C++ 线程有机会排空写入队列。"""
        process.terminate()

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, stop)
    server = None
    try:
        while not (session / 'meta.json').exists() or not (session / 'meta.json').stat().st_size:
            if process.poll() is not None:
                return process.returncode or 1
            time.sleep(0.05)
        if not args.no_web:
            try:
                server = make_server(open_session(session), args.port)
                threading.Thread(target=server.serve_forever, daemon=True).start()
                print('Live: http://127.0.0.1:%d' % args.port, flush=True)
            except (OSError, ValueError) as error:
                print('网页启动失败，继续本地录制：', error, file=sys.stderr)
        if not args.no_video:
            try:
                record_video(session, process)
            except OSError as error:
                print('视频写入失败，JPEG 和位姿仍由接收程序保存。', error, file=sys.stderr)
                process.wait()
                return 1
        return process.wait()
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait()
        if server:
            server.shutdown()
            server.server_close()


if __name__ == '__main__':
    sys.exit(main())
