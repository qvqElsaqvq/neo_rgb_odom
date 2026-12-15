#include "recorder.hpp"
#include <chrono>
#include <cstdio>
#include <iomanip>

namespace fs = std::filesystem;
namespace robobaton {

// 创建独占目录和索引，避免第二次运行覆盖历史数据。
bool Recorder::start(const fs::path& directory) {
    path_ = directory;
    if (!fs::create_directory(path_)) return false;
    fs::create_directory(path_ / "frames");
    frames_.open(path_ / "frames.csv");
    poses_.open(path_ / "poses.csv");
    frames_ << "seq,camera_t,file,source_width,source_height,source_seq,stamp_ns,host_mono_ns" << std::endl;
    poses_ << "seq,camera_t,host_mono_ns,px,py,pz,qx,qy,qz,qw,source_seq,stamp_ns" << std::endl;
    if (!frames_ || !poses_) return false;
    start_ns_ = std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
    std::ofstream meta(path_ / "meta.json");
    meta << R"({"schema":1,"kind":"neo","quaternion":"world_from_imu xyzw","timeline":"host_elapsed","record_images":true})";
    meta.close();
    if (!meta) return false;
    worker_ = std::thread(&Recorder::writeLoop, this);
    return true;
}

// 保留设备原始 JPEG 的引用，避免 RGB 再压缩。
void Recorder::image(const Image& frame) {
    enqueue({frame.header, frame.jpeg, {}, {}});
}

// 独立记录每个有效位姿，避免图像降帧导致漏记位姿。
void Recorder::pose(const Odometry& odom) {
    enqueue({odom.header, {}, odom.position, odom.orientation_xyzw});
}

// 限制卡顿时的队列长度，为体积小的位姿额外保留空间。
void Recorder::enqueue(Sample sample) {
    if (failed_) return;
    std::lock_guard<std::mutex> lock(mutex_);
    const bool is_pose = sample.jpeg.empty();
    if (queue_.size() >= (is_pose ? 128u : 16u)) {
        if (is_pose) ++dropped_poses_;
        else ++dropped_images_;
        return;
    }
    queue_.push_back(std::move(sample));
    wake_.notify_one();
}

// JPEG 完整关闭后才发布索引，网页不会读到只写了一部分的图像。
void Recorder::save(const Sample& sample) {
    const auto& h = sample.header;
    const double time = (h.host_ns - start_ns_) * 1e-9;
    const bool is_pose = sample.jpeg.empty();
    auto& out = is_pose ? poses_ : frames_;
    out << std::setprecision(17);
    if (is_pose) {
        out << ++poses_count_ << ',' << time << ',' << h.host_ns;
        for (double v : sample.position.val) out << ',' << v;
        for (double v : sample.rotation.val) out << ',' << v;
    } else {
        char name[64];
        std::snprintf(name, sizeof(name), "frames/frame_%012lu.jpg", images_ + 1);
        std::ofstream file(path_ / name, std::ios::binary);
        file.write(reinterpret_cast<const char*>(sample.jpeg.data), sample.jpeg.total());
        file.close();
        if (!file) { failed_ = true; return; }
        out << ++images_ << ',' << time << ',' << name << ",1080,1280";
    }
    out << ',' << h.seq << ',';
    if (h.stamp_ns) out << *h.stamp_ns;
    if (!is_pose) out << ',' << h.host_ns;
    out << std::endl;
    if (!out) failed_ = true;
}

// 原子更新记录状态，网页可检查排队丢帧和写入异常。
void Recorder::status(bool closed) {
    std::ofstream file(path_ / "status.tmp");
    file << std::boolalpha << "{\"closed\":" << closed
         << ",\"saved_frames\":" << images_ << ",\"saved_poses\":" << poses_count_
         << ",\"dropped_frames\":" << dropped_images_ << ",\"dropped_poses\":" << dropped_poses_
         << ",\"error\":\"" << (failed_ ? "写盘失败或剩余空间不足" : "") << "\"}";
    file.close();
    std::error_code ec;
    if (file) fs::rename(path_ / "status.tmp", path_ / "status.json", ec);
    if (!file || ec) failed_ = true;
}

// 在锁外做文件操作，低空间时停止写盘并保留已完成的文件。
void Recorder::writeLoop() {
    auto next_check = std::chrono::steady_clock::now();
    while (!failed_) {
        std::unique_lock<std::mutex> lock(mutex_);
        wake_.wait(lock, [&] { return closing_ || !queue_.empty(); });
        if (queue_.empty()) break;
        Sample sample = std::move(queue_.front());
        queue_.pop_front();
        lock.unlock();
        if (std::chrono::steady_clock::now() >= next_check) {
            std::error_code ec;
            auto space = fs::space(path_, ec);
            if (ec || space.available < 512ULL * 1024 * 1024) failed_ = true;
            status(false);
            next_check = std::chrono::steady_clock::now() + std::chrono::seconds(1);
        }
        if (!failed_) save(sample);
    }
    status(true);
    if (failed_) std::fprintf(stderr, "录制停止，请检查存储空间和写入权限。\n");
}

// 等待待写队列排空，记录失败时向启动脚本返回错误。
bool Recorder::finish() {
    if (worker_.joinable()) {
        {
            std::lock_guard<std::mutex> lock(mutex_);
            closing_ = true;
        }
        wake_.notify_one();
        worker_.join();
        std::fprintf(stderr, "保存 %lu 帧、%lu 条位姿，队列丢弃 %lu 帧、%lu 条位姿。\n",
                     images_, poses_count_, dropped_images_.load(), dropped_poses_.load());
    }
    return !failed_;
}

// 异常退出作用域时也先回收写入线程。
Recorder::~Recorder() { finish(); }

}  // namespace robobaton
