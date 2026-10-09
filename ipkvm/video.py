import ctypes as C
import logging
import threading
import time
from pathlib import Path

import cv2
import numpy as np

LOG = logging.getLogger(__name__)


class Video:
    def __init__(self, device='/dev/video20', width=1280, fps=30, quality=80):
        self.device, self.width, self.fps, self.quality = device, width, fps, quality
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.jpeg = None
        self.frame_id = 0
        self.clients = 0
        self.state = dict(signal=False, source_width=0, source_height=0, source_hz=0,
                          width=0, height=0, fps=0, jpeg_bytes=0, error='等待 HDMI 信号')
        self.lib = C.CDLL(str(Path(__file__).resolve().parents[1] / 'build/libcapture.so'))
        self.lib.capture_open.argtypes = [C.c_char_p, C.c_char_p, C.c_size_t]
        self.lib.capture_open.restype = C.c_void_p
        self.lib.capture_close.argtypes = [C.c_void_p]
        self.lib.capture_info.argtypes = [C.c_void_p, C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_double)]
        self.lib.capture_read.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t, C.c_int, C.c_int, C.c_int,
                                          C.POINTER(C.c_uint), C.c_char_p, C.c_size_t]
        self.lib.capture_signal_changed.argtypes = [C.c_void_p]
        self.thread = threading.Thread(target=self.run, name='hdmi-capture', daemon=True)

    def start(self):
        self.thread.start()

    def close(self):
        self.stop.set()
        self.thread.join(timeout=3)

    def status(self):
        with self.lock:
            return dict(self.state, target_fps=self.fps, quality=self.quality, viewers=self.clients)

    def frame(self):
        with self.lock:
            return self.frame_id, self.jpeg

    def configure(self, width, fps, quality):
        if any(type(n) is not int for n in (width, fps, quality)) or width not in (960, 1280, 1920) or fps not in (15, 30, 60) or quality not in (60, 70, 80, 90):
            raise ValueError('视频参数无效')
        with self.lock:
            self.width, self.fps, self.quality = width, fps, quality

    def run(self):
        cv2.setNumThreads(2)
        err = C.create_string_buffer(512)
        previous_error = ''
        while not self.stop.is_set():
            handle = None
            try:
                handle = self.lib.capture_open(self.device.encode(), err, len(err))
                if not handle:
                    raise OSError(err.value.decode(errors='replace'))
                w, h, hz = C.c_int(), C.c_int(), C.c_double()
                self.lib.capture_info(handle, C.byref(w), C.byref(h), C.byref(hz))
                LOG.info('HDMI %dx%d %.2f Hz', w.value, h.value, hz.value)
                with self.lock:
                    self.state.update(source_width=w.value, source_height=h.value, source_hz=round(hz.value, 2))
                out = None
                next_encode, last_frame, check_signal = 0, time.monotonic(), time.monotonic()
                fps_time, encoded = time.monotonic(), 0
                sequence = C.c_uint()
                while not self.stop.is_set():
                    now = time.monotonic()
                    with self.lock:
                        target_w, fps, quality, viewers = self.width, self.fps, self.quality, self.clients
                    ow = min(target_w, w.value)
                    oh = max(2, round(h.value * ow / w.value))
                    if out is None or out.shape != (oh, ow, 3):
                        out = np.empty((oh, ow, 3), dtype=np.uint8)
                    want = now >= next_encode
                    result = self.lib.capture_read(handle, out.ctypes.data, out.nbytes, ow, oh,
                                                   want, C.byref(sequence), err, len(err))
                    if result < 0:
                        raise OSError(err.value.decode(errors='replace'))
                    if result > 0:
                        last_frame = time.monotonic()
                        if want:
                            ok, image = cv2.imencode('.jpg', out, [cv2.IMWRITE_JPEG_QUALITY, quality])
                            if not ok:
                                raise OSError('JPEG 编码失败')
                            with self.lock:
                                self.jpeg = image.tobytes()
                                self.frame_id += 1
                                self.state.update(signal=True, width=ow, height=oh, jpeg_bytes=len(image), error='')
                            encoded += 1
                            next_encode = now + 1 / (fps if viewers else 1)
                    now = time.monotonic()
                    if now - last_frame > 1.5:
                        raise OSError('HDMI 暂无画面；检查信号或采集设备占用')
                    if now - check_signal > 2:
                        check_signal = now
                        if self.lib.capture_signal_changed(handle):
                            raise OSError('HDMI 信号改变，正在重新连接')
                    if now - fps_time >= 2:
                        with self.lock:
                            self.state['fps'] = round(encoded / (now - fps_time), 1)
                        encoded, fps_time = 0, now
                previous_error = ''
            except Exception as exc:
                message = str(exc)
                if message != previous_error:
                    LOG.warning('Video: %s', message)
                    previous_error = message
                with self.lock:
                    self.jpeg = None
                    self.state.update(signal=False, fps=0, error=message)
            finally:
                if handle:
                    self.lib.capture_close(handle)
            self.stop.wait(1)
