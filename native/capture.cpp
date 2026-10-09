// RK3588 HDMI RX: single-plane BGR carried by the V4L2 multi-planar API.
#include <linux/videodev2.h>
#include <linux/sync_file.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <poll.h>
#include <unistd.h>
#include <dirent.h>
#include <cerrno>
#include <cstdio>
#include <cstring>
#include <stdexcept>
#include <vector>
#include <set>
#include <opencv2/core.hpp>
#include <opencv2/imgproc.hpp>
#ifdef IPKVM_RGA
#include <rga/im2d.hpp>
#endif

static int xioctl(int fd, unsigned long op, void *arg) {
    int r; do { r = ioctl(fd, op, arg); } while (r < 0 && errno == EINTR); return r;
}
static bool hdmi_fence(int fd) {
    if (fd < 3) return false;
    sync_file_info info{}; sync_fence_info fence{};
    info.num_fences = 1; info.sync_fence_info = reinterpret_cast<uintptr_t>(&fence);
    return xioctl(fd, SYNC_IOC_FILE_INFO, &info) == 0 && info.num_fences == 1 &&
           strcmp(fence.driver_name, "rk_hdmirx") == 0;
}
static std::set<int> hdmi_fences() {
    std::set<int> result; DIR *dir = opendir("/proc/self/fd"); if (!dir) return result;
    while (auto ent = readdir(dir)) {
        if (ent->d_name[0] == '.') continue;
        int fd = atoi(ent->d_name); if (hdmi_fence(fd)) result.insert(fd);
    }
    closedir(dir); return result;
}
struct Mapping {
    void *p = MAP_FAILED; size_t size = 0;
#ifdef IPKVM_RGA
    int dma = -1; rga_buffer_handle_t rga = 0;
#endif
};
struct Capture {
    int fd = -1, width = 0, height = 0, stride = 0;
    double hz = 0; bool started = false;
    std::set<int> preexisting_fences;
    std::vector<Mapping> buffers;
#ifdef IPKVM_RGA
    rga_buffer_handle_t output_handle = 0;
    void *output_address = nullptr; size_t output_capacity = 0;
    bool use_rga = true;
#endif
    ~Capture() {
        if (fd >= 0 && started) { int type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE; xioctl(fd, VIDIOC_STREAMOFF, &type); }
        // STREAMOFF on this BSP does not close fences for still-queued buffers.
        if (fd >= 0) for (int fence : hdmi_fences())
            if (!preexisting_fences.count(fence)) close(fence);
#ifdef IPKVM_RGA
        if (output_handle) releasebuffer_handle(output_handle);
#endif
        for (auto &b : buffers) {
#ifdef IPKVM_RGA
            if (b.rga) releasebuffer_handle(b.rga);
            if (b.dma >= 0) close(b.dma);
#endif
            if (b.p != MAP_FAILED) munmap(b.p, b.size);
        }
        if (fd >= 0) close(fd);
    }
    void check(bool failed, const char *what) {
        if (failed) throw std::runtime_error(std::string(what) + ": " + strerror(errno));
    }
    void queue(unsigned index) {
        v4l2_buffer b{}; v4l2_plane p{};
        b.type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE; b.memory = V4L2_MEMORY_MMAP;
        b.index = index; b.length = 1; b.m.planes = &p;
        check(xioctl(fd, VIDIOC_QBUF, &b) < 0, "QBUF");
    }
    void open_device(const char *device) {
        preexisting_fences = hdmi_fences();
        fd = open(device, O_RDWR | O_NONBLOCK | O_CLOEXEC);
        check(fd < 0, "open HDMI");
        v4l2_capability cap{}; check(xioctl(fd, VIDIOC_QUERYCAP, &cap) < 0, "QUERYCAP");
        auto caps = (cap.capabilities & V4L2_CAP_DEVICE_CAPS) ? cap.device_caps : cap.capabilities;
        if (!(caps & V4L2_CAP_VIDEO_CAPTURE_MPLANE) || !(caps & V4L2_CAP_STREAMING))
            throw std::runtime_error("HDMI device does not support multi-planar streaming");
        v4l2_dv_timings t{};
        check(xioctl(fd, VIDIOC_QUERY_DV_TIMINGS, &t) < 0, "HDMI signal");
        width = t.bt.width; height = t.bt.height;
        if (width < 16 || height < 16 || width > 4096 || height > 2160) throw std::runtime_error("Unsupported HDMI size");
        const double totalx = width + t.bt.hfrontporch + t.bt.hsync + t.bt.hbackporch;
        const double totaly = height + t.bt.vfrontporch + t.bt.vsync + t.bt.vbackporch;
        hz = t.bt.pixelclock / (totalx * totaly);
        // Some RX drivers update their timing automatically; others need S_DV_TIMINGS.
        if (xioctl(fd, VIDIOC_S_DV_TIMINGS, &t) < 0 && errno != ENOTTY && errno != EINVAL)
            check(true, "S_DV_TIMINGS");
        v4l2_format f{}; f.type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE;
        f.fmt.pix_mp.width = width; f.fmt.pix_mp.height = height;
        f.fmt.pix_mp.pixelformat = V4L2_PIX_FMT_BGR24; f.fmt.pix_mp.field = V4L2_FIELD_NONE;
        f.fmt.pix_mp.num_planes = 1;
        check(xioctl(fd, VIDIOC_S_FMT, &f) < 0, "S_FMT");
        if (f.fmt.pix_mp.pixelformat != V4L2_PIX_FMT_BGR24 || f.fmt.pix_mp.num_planes != 1)
            throw std::runtime_error("HDMI driver did not accept BGR24");
        width = f.fmt.pix_mp.width; height = f.fmt.pix_mp.height;
        stride = f.fmt.pix_mp.plane_fmt[0].bytesperline;
        if (stride < width * 3) throw std::runtime_error("Invalid HDMI stride");
        v4l2_requestbuffers req{}; req.count = 4; req.type = f.type; req.memory = V4L2_MEMORY_MMAP;
        check(xioctl(fd, VIDIOC_REQBUFS, &req) < 0, "REQBUFS");
        if (req.count < 2 || req.count > 16) throw std::runtime_error("Invalid HDMI buffer count");
        buffers.resize(req.count);
        for (unsigned i = 0; i < req.count; ++i) {
            v4l2_buffer b{}; v4l2_plane p{};
            b.type = f.type; b.memory = V4L2_MEMORY_MMAP; b.index = i; b.length = 1; b.m.planes = &p;
            check(xioctl(fd, VIDIOC_QUERYBUF, &b) < 0, "QUERYBUF");
            buffers[i].size = p.length;
            if (p.length < size_t(stride) * height) throw std::runtime_error("Short HDMI buffer");
            buffers[i].p = mmap(nullptr, p.length, PROT_READ | PROT_WRITE, MAP_SHARED, fd, p.m.mem_offset);
            check(buffers[i].p == MAP_FAILED, "mmap");
#ifdef IPKVM_RGA
            v4l2_exportbuffer exp{}; exp.type = f.type; exp.index = i; exp.flags = O_CLOEXEC | O_RDWR;
            if (xioctl(fd, VIDIOC_EXPBUF, &exp) == 0) {
                buffers[i].dma = exp.fd;
                buffers[i].rga = importbuffer_fd(exp.fd, int(p.length));
            }
            if (!buffers[i].rga) use_rga = false;
#endif
            queue(i);
        }
        int type = f.type; check(xioctl(fd, VIDIOC_STREAMON, &type) < 0, "STREAMON"); started = true;
    }
    // Dequeue queued frames; only the most recent complete frame is copied.
    int read(unsigned char *dst, size_t capacity, int outw, int outh, bool image, unsigned *sequence) {
        pollfd p{fd, POLLIN | POLLPRI, 0};
        int ready; do { ready = poll(&p, 1, 250); } while (ready < 0 && errno == EINTR);
        check(ready < 0, "poll"); if (!ready) return 0;
        int held = -1; size_t offset = 0; bool good = false;
        try {
            for (size_t n = 0; n < buffers.size(); ++n) {
                v4l2_buffer b{}; v4l2_plane plane{};
                b.type = V4L2_BUF_TYPE_VIDEO_CAPTURE_MPLANE; b.memory = V4L2_MEMORY_MMAP;
                b.length = 1; b.m.planes = &plane;
                if (xioctl(fd, VIDIOC_DQBUF, &b) < 0) { if (errno == EAGAIN) break; check(true, "DQBUF"); }
                // FriendlyElec's low_latency driver exports a fence through timecode.userbits.
                // Wait before reading/requeueing the DMA buffer, then release precisely that fd.
                const auto *bits = b.timecode.userbits;
                uint32_t fence = uint32_t(bits[0]) | uint32_t(bits[1]) << 8 | uint32_t(bits[2]) << 16 | uint32_t(bits[3]) << 24;
                if (fence > 2 && fence < 0x7fffffff && hdmi_fence(int(fence))) {
                    pollfd fence_poll{int(fence), POLLIN, 0};
                    int done; do { done = poll(&fence_poll, 1, 250); } while (done < 0 && errno == EINTR);
                    close(int(fence));
                    if (done <= 0) throw std::runtime_error("HDMI DMA fence timeout");
                }
                if (b.index >= buffers.size()) throw std::runtime_error("Invalid buffer index");
                if (held >= 0) queue(held);
                held = b.index; offset = plane.data_offset; *sequence = b.sequence;
                good = !(b.flags & V4L2_BUF_FLAG_ERROR);
            }
            if (held < 0) return 0;
            if (image && good) {
                if (outw < 1 || outh < 1 || capacity < size_t(outw) * outh * 3 ||
                    offset + size_t(stride) * height > buffers[held].size)
                    throw std::runtime_error("Output buffer too small");
                bool resized = false;
#ifdef IPKVM_RGA
                if (use_rga && offset == 0 && stride % 3 == 0 && outw % 16 == 0) {
                    if (dst != output_address || capacity != output_capacity) {
                        if (output_handle) releasebuffer_handle(output_handle);
                        output_handle = importbuffer_virtualaddr(dst, int(capacity));
                        output_address = dst; output_capacity = capacity;
                    }
                    if (output_handle) {
                        auto src = wrapbuffer_handle(buffers[held].rga, width, height, RK_FORMAT_BGR_888, stride / 3, height);
                        auto target = wrapbuffer_handle(output_handle, outw, outh, RK_FORMAT_BGR_888);
                        resized = imresize(src, target) == IM_STATUS_SUCCESS;
                    }
                    if (!resized) { use_rga = false; fprintf(stderr, "RGA resize unavailable; using CPU\n"); }
                }
#endif
                if (!resized) {
                    cv::Mat src(height, width, CV_8UC3, static_cast<unsigned char*>(buffers[held].p) + offset, stride);
                    cv::Mat target(outh, outw, CV_8UC3, dst);
                    cv::resize(src, target, target.size(), 0, 0, cv::INTER_LINEAR);
                }
            }
            queue(held); held = -1; return good ? 1 : 0;
        } catch (...) { if (held >= 0) { try { queue(held); } catch (...) {} } throw; }
    }
};
static void error_text(char *e, size_t n, const char *msg) { if (n) snprintf(e, n, "%s", msg); }
extern "C" {
void *capture_open(const char *dev, char *err, size_t n) {
    auto c = new Capture;
    try { cv::setNumThreads(2); c->open_device(dev); return c; }
    catch (const std::exception &e) { error_text(err, n, e.what()); delete c; return nullptr; }
}
void capture_close(void *ctx) { delete static_cast<Capture*>(ctx); }
void capture_info(void *ctx, int *w, int *h, double *hz) {
    auto c = static_cast<Capture*>(ctx); *w = c->width; *h = c->height; *hz = c->hz;
}
int capture_read(void *ctx, unsigned char *dst, size_t capacity, int w, int h, int want, unsigned *seq, char *err, size_t n) {
    try { return static_cast<Capture*>(ctx)->read(dst, capacity, w, h, want, seq); }
    catch (const std::exception &e) { error_text(err, n, e.what()); return -1; }
}
int capture_signal_changed(void *ctx) {
    auto c = static_cast<Capture*>(ctx); v4l2_dv_timings t{};
    if (xioctl(c->fd, VIDIOC_QUERY_DV_TIMINGS, &t) < 0) return 1;
    return t.bt.width != unsigned(c->width) || t.bt.height != unsigned(c->height);
}
}
