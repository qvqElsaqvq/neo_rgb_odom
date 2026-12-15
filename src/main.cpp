#include "neo_client.hpp"
#include "recorder.hpp"

#include <chrono>
#include <csignal>
#include <cstdio>
#include <atomic>
#if NEO_LOCAL_VIEWER
#include <opencv2/imgproc.hpp>
#include <opencv2/highgui.hpp>
#endif

namespace {
robobaton::NeoClient client;
robobaton::Recorder recorder;
bool recording = false;
// 位姿线程累加，图像线程定期取走计数，不阻塞录制。
std::atomic<unsigned> pose_count{0};

// 每收到一条有效位姿立即交给记录器或打印，同时累计样本数
void onOdometry(const robobaton::Odometry& odom) {
    ++pose_count;
    if (recording) {
        // 板端录制时只打印每秒统计，避免逐条 SSH 输出拖慢接收。
        recorder.pose(odom);
        return;
    }
    std::printf("p(m) [%.3f %.3f %.3f]  q(xyzw) [%.4f %.4f %.4f %.4f]\n",
                odom.position[0], odom.position[1], odom.position[2], odom.orientation_xyzw[0],
                odom.orientation_xyzw[1], odom.orientation_xyzw[2], odom.orientation_xyzw[3]);
}

// 每帧接收 RGB 矩阵，每隔约一秒打印两路实测频率
void onImage(const robobaton::Image& frame) {
    cv::Mat rgb = frame.rgb;  // 共享像素内存，可直接交给自己的图像处理函数

    if (recording) recorder.image(frame);
#if NEO_LOCAL_VIEWER
    // 保留桌面预览，交叉编译时由 CMake 关闭本地窗口。
    cv::Mat image;
    cv::cvtColor(rgb, image, cv::COLOR_RGB2BGR);
    cv::imshow("image", image);
    cv::waitKey(1);
#endif

    // 逐帧处理代码放在这里，放在下面的提前返回之后会漏掉大部分帧
    // 只限制终端统计的打印频率，图像与位姿按实际到达频率回调
    using Clock = std::chrono::steady_clock;
    static Clock::time_point start;
    static unsigned images = 0;
    const auto now = Clock::now();
    // 以首帧到达时间作为统计起点，排除连接耗时和首帧前收到的位姿
    if (start == Clock::time_point{}) {
        start = now;
        pose_count = 0;
        return;
    }
    ++images;
    // 用实际经过的秒数作分母，避免把打印间隔假定为恰好一秒
    const double elapsed = std::chrono::duration<double>(now - start).count();
    if (elapsed < 1.0) return;

    const unsigned poses = pose_count.exchange(0);
    std::printf("RGB %dx%d  %.1f fps  |  odometry %.1f Hz\n",
                rgb.cols, rgb.rows, images / elapsed, poses / elapsed);
    std::fflush(stdout);
    // 新周期从本次打印对应的图像开始计时
    images = 0;
    start = now;
}
}  // namespace

// 程序入口负责选择配置、注册退出信号并将两个回调传给客户端
int main(int argc, char** argv) {
    const char* path = argc > 1 ? argv[1] : "config/neo.yaml";
    // Ctrl+C 和终止信号只设置停止标志，由接收线程自行结束传输
    std::signal(SIGINT, [](int) { client.stop(); });
    std::signal(SIGTERM, [](int) { client.stop(); });
    try {
        if (argc > 2) {
            if (argc != 4 || std::string(argv[2]) != "--record") {
                std::fprintf(stderr, "用法：%s config/neo.yaml [--record 新会话目录]\n", argv[0]);
                return 2;
            }
            recording = recorder.start(argv[3]);
            if (!recording) {
                std::fprintf(stderr, "无法创建会话，请检查父目录、权限及重名目录。\n");
                return 1;
            }
        }
        // run 会阻塞到两路接收结束，退出码 0 表示正常停止
        const bool ok = client.run(path, onImage, onOdometry);
        return recorder.finish() && ok ? 0 : 1;
    } catch (const std::exception& error) {
        std::fprintf(stderr, "启动失败，%s\n", error.what());
        return 1;
    }
}
