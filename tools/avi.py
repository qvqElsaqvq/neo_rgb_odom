"""将原始 JPEG 封装为有索引的 MJPEG AVI，板端只需 Python 标准库。"""
import csv
import os
from pathlib import Path
from struct import pack


def chunk(tag, payload):
    """RIFF 数据块按偶数字节对齐，长度字段只计有效负载。"""
    return tag + pack('<I', len(payload)) + payload + b'\0' * (len(payload) % 2)


def header(width, height, count, interval, largest, payload_size):
    """生成单视频流 AVI 头，封卷时回填平均帧间隔、总帧数和索引大小。"""
    main = pack('<14I', interval, min(0xffffffff, int(largest * 1e6 / interval)), 0, 16, count,
                0, 1, largest, width, height, 0, 0, 0, 0)
    stream = pack('<4s4sIHH8I4h', b'vids', b'MJPG', 0, 0, 0, 0, interval,
                  1000000, 0, count, largest, 0xffffffff, 0, 0, 0, width, height)
    fmt = pack('<IiiHH4sIiiII', 40, width, height, 1, 24, b'MJPG',
               width * height * 3, 0, 0, 0, 0)
    video = chunk(b'LIST', b'strl' + chunk(b'strh', stream) + chunk(b'strf', fmt))
    hdrl = chunk(b'LIST', b'hdrl' + chunk(b'avih', main) + video)
    total = 4 + len(hdrl) + 12 + payload_size + 8 + count * 16
    return b'RIFF' + pack('<I', total) + b'AVI ' + hdrl + b'LIST' + pack('<I', 4 + payload_size) + b'movi'


class Video:
    """按时间和大小分段，完成索引后再将临时文件发布为 AVI。"""
    def __init__(self, path):
        self.path = Path(path)
        self.file = None
        self.number = 0

    def append(self, row):
        """从已完成的图像文件读取压缩字节，不再解码或重新编码。"""
        time = float(row['camera_t'])
        if self.file and (time - self.start >= 60 or self.size >= 512 * 1024**2):
            self.close()
        if self.file is None:
            self.number += 1
            self.start = time
            self.width = int(row['source_width'])
            self.height = int(row['source_height'])
            self.size = self.largest = 0
            self.index = bytearray()
            self.output = self.path / ('color_%04d.avi' % self.number)
            self.file = self.output.with_suffix('.avi.part').open('xb')
            self.file.write(header(self.width, self.height, 0, 33333, 0, 0))
        jpeg = (self.path / row['file']).read_bytes()
        self.file.write(pack('<4sI', b'00dc', len(jpeg)))
        self.file.write(jpeg)
        if len(jpeg) % 2:
            self.file.write(b'\0')
        self.index.extend(pack('<4sIII', b'00dc', 16, self.size + 4, len(jpeg)))
        self.size += 8 + len(jpeg) + len(jpeg) % 2
        self.largest = max(self.largest, len(jpeg))
        self.end = time

    def close(self):
        """按本段实测时长写入恒定帧率，逐帧时间另存于 frames.csv。"""
        if not self.file:
            return
        count = len(self.index) // 16
        interval = round((self.end - self.start) * 1e6 / (count - 1)) if count > 1 else 33333
        with self.file as out:
            out.write(chunk(b'idx1', self.index))
            out.seek(0)
            out.write(header(self.width, self.height, count, max(1, interval), self.largest, self.size))
        self.file = None
        os.replace(out.name, self.output)


def record_video(path, process):
    """跟随 CSV 增量生成视频，主进程退出后读完剩余完整行。"""
    import time
    video = Video(path)
    with (path / 'frames.csv').open() as file:
        fields = next(csv.reader([file.readline()]))
        while True:
            finished = process.poll() is not None
            offset = file.tell()
            line = file.readline()
            if line.endswith('\n'):
                video.append(dict(zip(fields, next(csv.reader([line])))))
            elif finished:
                break
            else:
                file.seek(offset)
                time.sleep(0.04)
    video.close()
