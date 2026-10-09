#!/usr/bin/python3
"""Hardware integration test; stop the IPKVM/YOLO capture service before running."""
import ctypes as C
import os
import time
from pathlib import Path

import cv2
import numpy as np

lib = C.CDLL(str(Path(__file__).resolve().parents[1] / 'build/libcapture.so'))
lib.capture_open.argtypes = [C.c_char_p, C.c_char_p, C.c_size_t]
lib.capture_open.restype = C.c_void_p
lib.capture_close.argtypes = [C.c_void_p]
lib.capture_info.argtypes = [C.c_void_p, C.POINTER(C.c_int), C.POINTER(C.c_int), C.POINTER(C.c_double)]
lib.capture_read.argtypes = [C.c_void_p, C.c_void_p, C.c_size_t, C.c_int, C.c_int, C.c_int,
                            C.POINTER(C.c_uint), C.c_char_p, C.c_size_t]


def sync_fds():
    result = set()
    for path in Path('/proc/self/fd').iterdir():
        try:
            if os.readlink(path) == 'anon_inode:sync_file':
                result.add(path.name)
        except OSError:
            pass
    return result


for cycle in range(3):
    before = sync_fds()
    err = C.create_string_buffer(512)
    handle = lib.capture_open(b'/dev/video20', err, 512)
    assert handle, err.value.decode()
    try:
        w, h, hz = C.c_int(), C.c_int(), C.c_double()
        lib.capture_info(handle, C.byref(w), C.byref(h), C.byref(hz))
        ow = min(1280, w.value)
        oh = round(h.value * ow / w.value)
        image = np.empty((oh, ow, 3), np.uint8)
        sequence, count, start = C.c_uint(), 0, time.monotonic()
        while time.monotonic() - start < 3:
            r = lib.capture_read(handle, image.ctypes.data, image.nbytes, ow, oh, 1,
                                 C.byref(sequence), err, 512)
            assert r >= 0, err.value.decode()
            count += r > 0
        assert count >= 10, 'Insufficient captured frames'
        ok, jpeg = cv2.imencode('.jpg', image)
        assert ok and cv2.imdecode(jpeg, cv2.IMREAD_COLOR).shape == image.shape
        assert len(sync_fds() - before) <= 5, 'Fence descriptors are accumulating'
        print(f'Cycle {cycle+1}: {w.value}x{h.value} @{hz.value:.2f} Hz; '
              f'{count/(time.monotonic()-start):.1f} resized frames/s; JPEG verified', flush=True)
    finally:
        lib.capture_close(handle)
    assert sync_fds() == before, 'Fence descriptors leaked after capture close'
print('PASS: capture, resize, JPEG, three reconnects and fence cleanup')
