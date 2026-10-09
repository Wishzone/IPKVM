#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p build
rga_flags=""
if [ -f /usr/include/rga/im2d.hpp ]; then
    rga_flags="-DIPKVM_RGA -lrga"
fi
g++ -O3 -Wall -Wextra -std=c++17 -shared -fPIC native/capture.cpp \
    $(pkg-config --cflags opencv4) -lopencv_core -lopencv_imgproc $rga_flags -o build/libcapture.next.so
mv -f build/libcapture.next.so build/libcapture.so
