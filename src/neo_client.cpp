#include "neo_client.hpp"
#include "rbh1.hpp"

#include <curl/curl.h>
#include <json-c/json.h>
#include <opencv2/imgcodecs.hpp>
#include <opencv2/imgproc.hpp>

#include <cmath>
#include <cstdio>
#include <cstring>
#include <limits>
#include <memory>
#include <thread>
#include <chrono>

namespace robobaton {
namespace {

// 用智能指针绑定对应的 C 库释放函数，提前返回时也能回收资源
using Json = std::unique_ptr<json_object, decltype(&json_object_put)>;
using Curl = std::unique_ptr<CURL, decltype(&curl_easy_cleanup)>;

// 将指定长度的字节解析成由智能指针管理的 JSON 对象
Json parse(const std::uint8_t* data, std::size_t size) {
    // 网络缓冲区可能紧跟 JPEG 数据，先按长度截取 JSON 并补上字符串结束符
    std::string text(reinterpret_cast<const char*>(data), size);
    return Json(json_tokener_parse(text.c_str()), json_object_put);
}

// 从父对象借用指定字段，其有效期受父对象限制
json_object* field(json_object* obj, const char* key) {
    return json_object_object_get(obj, key);
}

// 提取字符串字段，缺失或类型不匹配时返回空串
std::string stringField(json_object* obj, const char* key) {
    auto* value = field(obj, key);
    return json_object_is_type(value, json_type_string) ? json_object_get_string(value) : "";
}

// 读取源序号和设备时间，将有效的秒与纳秒合成一个整数时间戳
bool readHeader(json_object* root, Header& header) {
    // 统一在解码前记录到达时间，供两路数据在主机时间轴上回放。
    header.host_ns = std::chrono::duration_cast<std::chrono::nanoseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
    auto* source = field(root, "header");

    // 序号按原始字符串保存，避免大整数经浮点转换后丢失精度
    header.seq = stringField(source, "seq");
    if (header.seq.empty() || header.seq.find_first_not_of("0123456789") != std::string::npos)
        return false;

    auto* stamp = field(source, "stamp");
    // 设备允许时间戳为空，这时仍交付数据并保留空的 stamp_ns
    if (!stamp)
        return true;

    auto* sec = field(stamp, "sec");
    auto* ns = field(stamp, "nanosec");
    if (!json_object_is_type(sec, json_type_int) || !json_object_is_type(ns, json_type_int))
        return false;
    const auto seconds = json_object_get_int64(sec);
    const auto nanos = json_object_get_int64(ns);
    // 先检查纳秒范围和乘加上限，避免合并时间时发生有符号整数溢出
    if (seconds < 0 || nanos < 0 || nanos >= 1000000000 ||
        seconds > (std::numeric_limits<std::int64_t>::max() - nanos) / 1000000000)
        return false;
    header.stamp_ns = seconds * 1000000000 + nanos;
    return true;
}

// 按字段名读取位置或四元数，检查每个分量的类型和数值有效性
template<int N>
bool readVector(json_object* obj, cv::Vec<double, N>& vector) {
    // N 为 3 时取 xyz，N 为 4 时再取 w，顺序与 JSON 中的排列无关
    const char* keys[] = {"x", "y", "z", "w"};
    for (int i = 0; i < N; ++i) {
        auto* value = field(obj, keys[i]);
        // 整数和小数都是合法分量，字符串或缺失值会导致本次解析失败
        if (!json_object_is_type(value, json_type_double) &&
            !json_object_is_type(value, json_type_int))
            return false;
        vector[i] = json_object_get_double(value);
        if (!std::isfinite(vector[i]))
            return false;
    }
    return true;
}

// 解析一条里程计消息，仅在位姿有效时调用应用层的 on_pose
bool readPose(const Bytes& bytes, const NeoClient::PoseHandler& on_pose) {
    auto root = parse(bytes.data(), bytes.size());
    json_object* pose = nullptr;
    // 缺少 pose 字段表示报文不完整，而显式的 null 表示当前暂无定位
    if (!json_object_object_get_ex(root.get(), "pose", &pose)) return false;
    if (!pose) return true;  // 初始化或失跟时 pose 为 null，等待下一帧
    Odometry odom;
    if (!readHeader(root.get(), odom.header) ||
        !readVector(field(pose, "position"), odom.position) ||
        !readVector(field(pose, "orientation"), odom.orientation_xyzw))
        return false;
    // 此处进入 main.cpp 注册的 onOdometry，回调在位姿接收线程内执行
    on_pose(odom);
    return true;
}

// 从完整的 color 消息中提取 JPEG，解码成 RGB 矩阵并交给图像回调
bool readImage(const Bytes& bytes, const NeoClient::ImageHandler& on_image) {
    // color 格式 7：4 字节小端长度，随后是帧信息 JSON 和一张完整 JPEG
    if (bytes.size() < 9) return false;
    const auto length = little(bytes.data(), 4);
    // 检查元数据长度，并为 JPEG 起止标记至少留下 4 字节
    if (length == 0 || length > 508 || length + 8 > bytes.size()) return false;
    auto meta = parse(bytes.data() + 4, length);
    Image frame;
    if (!readHeader(meta.get(), frame.header)) return false;
    // 跳过长度字段和 JSON，剩余字节才是交给 OpenCV 的 JPEG 码流
    const auto* jpeg = bytes.data() + 4 + length;
    const auto size = bytes.size() - 4 - length;
    // 检查单帧长度以及 JPEG 的起始标记 FF D8 和结束标记 FF D9
    if (size > 2 * 1024 * 1024 || jpeg[0] != 0xff || jpeg[1] != 0xd8 ||
        jpeg[size - 2] != 0xff || jpeg[size - 1] != 0xd9) return false;
    // RBH1 缓存会在回调结束后复用，复制一份压缩数据供异步写盘。
    frame.jpeg.create(1, static_cast<int>(size), CV_8UC1);
    std::memcpy(frame.jpeg.data, jpeg, size);
    // 忽略 EXIF 的自动旋转，保持设备输出的宽高及像素方向
    cv::Mat bgr = cv::imdecode(frame.jpeg, cv::IMREAD_COLOR | cv::IMREAD_IGNORE_ORIENTATION);
    if (bgr.cols != 1080 || bgr.rows != 1280) return false;
    // OpenCV 默认按 BGR 解码，交换红蓝通道后再交付应用
    cv::cvtColor(bgr, frame.rgb, cv::COLOR_BGR2RGB);
    on_image(frame);
    return true;
}

// 本地配置只包含访问地址和 MJPEG 编码参数
struct Config {
    std::string origin;
    int fps = 30;
    int quality = 80;
};

// 从 YAML 读取设备地址、目标帧率和 JPEG 质量并检查范围
bool loadConfig(const std::string& path, Config& cfg) {
    cv::FileStorage file(path, cv::FileStorage::READ);
    if (!file.isOpened())
        return false;
    file["origin"] >> cfg.origin;
    file["fps"] >> cfg.fps;
    file["quality"] >> cfg.quality;
    // 统一去掉地址末尾的斜杠，避免与后面以斜杠开头的 API 路径重复
    if (!cfg.origin.empty() && cfg.origin.back() == '/') cfg.origin.pop_back();
    return (cfg.origin.rfind("http://", 0) == 0 || cfg.origin.rfind("https://", 0) == 0) &&
           cfg.fps > 0 && cfg.fps <= 60 && cfg.quality > 0 && cfg.quality <= 90;
}

// 创建 HTTP 请求句柄并设置各请求共用的连接选项
Curl connectTo(const std::string& url) {
    Curl curl(curl_easy_init(), curl_easy_cleanup);
    if (!curl) return curl;
    curl_easy_setopt(curl.get(), CURLOPT_URL, url.c_str());
    // 通过 USB 虚拟网卡直连设备，绕过主机上设置的网络代理
    curl_easy_setopt(curl.get(), CURLOPT_NOPROXY, "*");
    // 多线程下禁用 libcurl 的信号处理，连接阶段最多等待 5 秒
    curl_easy_setopt(curl.get(), CURLOPT_NOSIGNAL, 1L);
    curl_easy_setopt(curl.get(), CURLOPT_CONNECTTIMEOUT, 5L);
    return curl;
}

// 向模块提交全局 MJPEG 参数，这个请求仅配置彩色编码，VIO 由设备另行启动
bool configureColor(const Config& cfg) {
    auto curl = connectTo(cfg.origin + "/api/color/config");
    if (!curl) return false;
    // 按接口要求一次传入编码格式、目标帧率和质量三个字段
    char body[128];
    std::snprintf(body, sizeof(body), R"({"codec":"mjpeg","fps":%d,"quality":%d})",
                  cfg.fps, cfg.quality);
    auto* headers = curl_slist_append(nullptr, "Content-Type: application/json");
    if (!headers) return false;
    curl_easy_setopt(curl.get(), CURLOPT_HTTPHEADER, headers);
    // 设置 POSTFIELDS 后，libcurl 会发送 POST 请求并计算正文长度
    curl_easy_setopt(curl.get(), CURLOPT_POSTFIELDS, body);
    curl_easy_setopt(curl.get(), CURLOPT_TIMEOUT, 12L);
    // 实际编码与帧率在接收首条 metadata 时确认
    // 消费响应正文并返回已接收字节数，避免 libcurl 把配置 JSON 打印到终端
    curl_easy_setopt(curl.get(), CURLOPT_WRITEFUNCTION,
                     +[](char*, size_t size, size_t count, void*) { return size * count; });
    const auto result = curl_easy_perform(curl.get());
    curl_slist_free_all(headers);
    long status = 0;
    curl_easy_getinfo(curl.get(), CURLINFO_RESPONSE_CODE, &status);
    // 传输成功且设备返回 HTTP 200，才继续打开两条实时流
    if (result == CURLE_OK && status == 200) return true;
    if (result != CURLE_OK)
        std::fprintf(stderr, "连接 %s 失败，%s\n", cfg.origin.c_str(), curl_easy_strerror(result));
    else
        std::fprintf(stderr, "设置 MJPEG %d fps 失败，HTTP %ld。请检查帧率及图像通道占用。\n",
                     cfg.fps, status);
    return false;
}

// 参照官方 client.cpp，每个连接独立校验 metadata 并重组 RBH1
struct Stream {
    const Config& cfg;
    std::atomic<bool>& stopped;
    const NeoClient::ImageHandler& on_image;
    const NeoClient::PoseHandler& on_pose;
    bool color;
    Decoder decoder{color};
    bool ready = false;
    Curl curl{nullptr, curl_easy_cleanup};

    // 返回当前连接使用的订阅名称，同时用作错误提示中的通道名
    const char* name() const { return color ? "color" : "odometry"; }

    // 区分控制和业务消息，校验流信息后将完整负载分发给相应的解析函数
    bool message(int channel, const Bytes& bytes) {
        if (stopped) return false;
        // 先收到并校验 metadata 才能确定后续业务消息应按哪种格式解析
        if (channel != 0) {
            if (!ready) return false;
            return color ? readImage(bytes, on_image) : readPose(bytes, on_pose);
        }
        auto root = parse(bytes.data(), bytes.size());
        const auto type = stringField(root.get(), "type");
        if (type.empty() || type == "error") return false;
        if (type != "metadata") return true;  // 跳过心跳
        // 核对 HTTP 响应类型，确认收到的是设备的二进制流
        char* content_type = nullptr;
        curl_easy_getinfo(curl.get(), CURLINFO_CONTENT_TYPE, &content_type);
        if (!content_type || std::strcmp(content_type, "application/vnd.robobaton.stream") != 0)
            return false;
        // 每个连接只允许映射一个通道，名称、通道号和格式号必须同时匹配
        auto* channels = field(field(root.get(), "stream"), "channels");
        if (ready || !json_object_is_type(channels, json_type_array) ||
            json_object_array_length(channels) != 1) return false;
        auto* entry = json_object_array_get_idx(channels, 0);
        if (stringField(entry, "name") != name() ||
            json_object_get_int(field(entry, "id")) != (color ? 4 : 2) ||
            json_object_get_int(field(entry, "format")) != (color ? 7 : 1)) return false;
        // 核对设备实际采用的编码、目标帧率和尺寸。实际到达频率由 main.cpp 统计
        if (color) {
            auto* config = field(root.get(), "config");
            if (stringField(config, "codec") != "mjpeg" ||
                json_object_get_int(field(config, "fps")) != cfg.fps ||
                json_object_get_int(field(config, "width")) != 1080 ||
                json_object_get_int(field(config, "height")) != 1280) {
                std::fprintf(stderr, "彩色流实际配置与请求不符，收到 %s\n",
                             json_object_to_json_string(config));
                return false;
            }
        }
        ready = true;
        return true;
    }

    // 作为 libcurl 写回调接收网络字节，将完整消息交给当前连接的 message
    static size_t receive(char* data, size_t size, size_t count, void* context) noexcept {
        // 通过 CURLOPT_WRITEDATA 传回的 this 找到该连接自己的解码器
        auto& stream = *static_cast<Stream*>(context);
        // OpenCV 及用户回调的异常不能越过 libcurl 的 C 回调边界
        try {
            const bool ok = stream.decoder.feed(data, size * count, [&](int channel, const Bytes& bytes) {
                return stream.message(channel, bytes);
            });
            // 返回全部字节数表示本批已接收，返回 0 会让 libcurl 中止传输
            return ok ? size * count : 0;
        } catch (...) {
            std::fprintf(stderr, "%s 解码或用户回调异常。\n", stream.name());
            return 0;
        }
    }

    // 周期性检查共享停止标志，使暂时没有数据的连接也能响应退出请求
    static int progress(void* context, curl_off_t, curl_off_t, curl_off_t, curl_off_t) {
        return static_cast<Stream*>(context)->stopped.load() ? 1 : 0;
    }

    // 订阅一个通道并阻塞接收，主动停止或任一路断流时结束双路接收
    bool listen() {
        curl = connectTo(cfg.origin + "/api/stream?channels=" + name());
        if (!curl) {
            stopped = true;
            return false;
        }
        // 分别注册数据回调和进度回调，两者都使用本连接对象作为上下文
        curl_easy_setopt(curl.get(), CURLOPT_WRITEFUNCTION, receive);
        curl_easy_setopt(curl.get(), CURLOPT_WRITEDATA, this);
        curl_easy_setopt(curl.get(), CURLOPT_NOPROGRESS, 0L);
        curl_easy_setopt(curl.get(), CURLOPT_XFERINFOFUNCTION, progress);
        curl_easy_setopt(curl.get(), CURLOPT_XFERINFODATA, this);
        curl_easy_setopt(curl.get(), CURLOPT_FAILONERROR, 1L);
        // 连续 15 秒平均速率低于每秒 1 字节时结束传输，避免连接长时间卡住
        curl_easy_setopt(curl.get(), CURLOPT_LOW_SPEED_LIMIT, 1L);
        curl_easy_setopt(curl.get(), CURLOPT_LOW_SPEED_TIME, 15L);
        // 传输期间 libcurl 反复调用 receive 和 progress，连接结束后才返回
        const auto result = curl_easy_perform(curl.get());
        // 原子地通知另一路停止，同时读取旧值。已有停止请求时避免重复报告断流
        if (stopped.exchange(true)) return true;
        long status = 0;
        curl_easy_getinfo(curl.get(), CURLINFO_RESPONSE_CODE, &status);
        const char* reason = result == CURLE_OK ? "数据流已结束" : curl_easy_strerror(result);
        if (result == CURLE_WRITE_ERROR) reason = "RBH1、图像或位姿解析失败";
        std::fprintf(stderr, "%s 断开，HTTP %ld，%s\n", name(), status, reason);
        return false;
    }
};

}  // namespace

// 组织整个接收流程，从读取配置到并行订阅，最后等待两个线程都退出
bool NeoClient::run(const std::string& path, ImageHandler on_image, PoseHandler on_pose) {
    Config cfg;
    if (!loadConfig(path, cfg) || !on_image || !on_pose) {
        std::fprintf(stderr, "请检查配置文件 %s 和两个回调。\n", path.c_str());
        return false;
    }
    // 全局初始化在创建接收线程之前执行，进程结束时统一清理
    struct CurlRuntime {
        CURLcode status = curl_global_init(CURL_GLOBAL_DEFAULT);
        // 在进程退出时释放初始化成功的 libcurl 全局资源
        ~CurlRuntime() { if (status == CURLE_OK) curl_global_cleanup(); }
    };
    static CurlRuntime runtime;
    if (runtime.status != CURLE_OK) return false;
    stopped_ = false;
    // 当前程序只配置彩色并订阅数据。若模块尚未启动 VIO，需通过自启、网页或独立控制请求启动
    bool ok = configureColor(cfg);
    if (ok && !stopped_) {
        // 两条连接共享停止标志，各自维护独立的 HTTP 句柄、分片缓冲区和元数据状态
        Stream color{cfg, stopped_, on_image, on_pose, true};
        Stream odom{cfg, stopped_, on_image, on_pose, false};
        bool color_ok = false;
        // 工作线程负责图像解码，调用 run 的线程接收位姿，避免 JPEG 解码阻塞位姿接收
        std::thread worker([&] { color_ok = color.listen(); });
        const bool pose_ok = odom.listen();
        // 等待图像线程退出后再读取 color_ok，保证线程引用的局部对象仍然有效
        worker.join();
        ok = color_ok && pose_ok;
    }
    return ok;
}

}  // namespace robobaton
