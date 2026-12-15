#pragma once

#include <atomic>
#include <cstdint>
#include <functional>
#include <optional>
#include <string>
#include <opencv2/core.hpp>

namespace robobaton {

// 图像和位姿各自携带源序号与时间戳，两路序号独立计数
struct Header {
    std::string seq;                       // 设备源序号，保留十进制字符串
    std::optional<std::int64_t> stamp_ns;  // 设备单调时钟，未同步时为空
    std::int64_t host_ns = 0;  // 主机收到完整业务消息的单调时间
};

// 一帧解码后的彩色图像，时间戳对应曝光中点
struct Image {
    Header header;
    cv::Mat rgb;  // CV_8UC3，通道依次为 R、G、B
    cv::Mat jpeg; // 设备发来的压缩字节，调试录制时直接保存
};

// 一次有效的 VIO 位姿估计，时间戳对应算法状态时刻
struct Odometry {
    Header header;
    cv::Vec3d position;          // IMU 原点在局部世界系中的位置，单位 m
    cv::Vec4d orientation_xyzw;  // world_from_imu
};

// 管理两条 HTTP 长连接，通过回调向应用交付 RGB 图像和有效位姿
class NeoClient {
public:
    // 回调参数按引用传入。跨回调保留数据时，复制结构体或按值保存 Mat
    using ImageHandler = std::function<void(const Image&)>;
    using PoseHandler = std::function<void(const Odometry&)>;

    // 读取配置、设置彩色编码并持续接收两路数据，正常停止返回 true
    // 阻塞运行。图像和位姿分别在两个线程中回调，stop() 可从任一线程调用
    bool run(const std::string& config_path, ImageHandler on_image, PoseHandler on_pose);
    // 通知两条连接退出，模块上的 VIO 继续按原有状态运行
    void stop() noexcept { stopped_ = true; }

private:
    // 两个接收线程都会读写停止标志，使用原子变量避免数据竞争
    std::atomic<bool> stopped_{false};
};

}  // namespace robobaton
