#pragma once
#include "neo_client.hpp"

#include <condition_variable>
#include <deque>
#include <filesystem>
#include <fstream>
#include <mutex>
#include <thread>

namespace robobaton {

// 一次运行对应一个独立目录。回调负责入队，工作线程顺序写盘。
class Recorder {
public:
    bool start(const std::filesystem::path& directory);
    void image(const Image& frame);
    void pose(const Odometry& odom);
    bool finish();
    ~Recorder();

private:
    struct Sample {
        Header header;
        cv::Mat jpeg;       // 非空时为图像样本
        cv::Vec3d position;
        cv::Vec4d rotation;
    };
    void enqueue(Sample sample);
    void writeLoop();
    void save(const Sample& sample);
    void status(bool closed);

    std::filesystem::path path_;
    std::ofstream frames_, poses_;
    std::thread worker_;
    std::deque<Sample> queue_;
    std::mutex mutex_;
    std::condition_variable wake_;
    bool closing_ = false;
    std::atomic<bool> failed_{false};
    std::atomic<unsigned long> dropped_images_{0}, dropped_poses_{0};
    unsigned long images_ = 0, poses_count_ = 0;
    std::int64_t start_ns_ = 0;
};
}  // namespace robobaton
