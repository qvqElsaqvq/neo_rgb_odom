#pragma once

#include <cstdint>
#include <cstring>
#include <vector>

namespace robobaton {

using Bytes = std::vector<std::uint8_t>;

// 按小端顺序从连续字节中还原协议头里的无符号整数。
inline std::uint64_t little(const std::uint8_t* data, int length) {
    std::uint64_t value = 0;
    // 第一个字节占最低 8 位，每往后一个字节，左移量增加 8 位。
    for (int i = 0; i < length; ++i)
        value |= std::uint64_t(data[i]) << (8 * i);
    return value;
}

// 每条 HTTP 连接只有一个业务通道。控制消息可以穿插在业务分片之间。
class Decoder {
    // 保存一条消息已收到的负载、所属传输序号和预期总长度。
    struct Message {
        Bytes data;
        std::uint64_t sequence = 0;
        std::size_t total = 0;
    };
    Message control_, sample_;
    // 暂存尚未凑齐完整分片的网络字节，跨多次 feed 调用保留。
    Bytes input_;
    int channel_, format_;

public:
    // 按订阅类型选择期望的通道号与格式号，彩色为 4/7，位姿为 2/1。
    explicit Decoder(bool color) : channel_(color ? 4 : 2), format_(color ? 7 : 1) {}

    // 将新字节拼入缓存，按顺序重组分片，每完成一条消息就调用 handle。
    // libcurl 已去掉 HTTP chunked 封装，单次传入可能是半个包或多个包。
    template<class Handler>
    bool feed(const char* data, std::size_t length, Handler handle) {
        input_.insert(input_.end(), data, data + length);
        std::size_t used = 0;
        // 只有收齐固定的 40 字节头，才能安全读取后面的字段。
        while (input_.size() - used >= 40) {
            const auto* p = input_.data() + used;
            const int channel = little(p + 8, 2);
            const int format = little(p + 10, 2);
            const auto flags = little(p + 12, 4);
            // sequence 属于本连接的传输层，图像和位姿自身的序号另见 header.seq。
            const auto sequence = little(p + 16, 8);
            // total 是整条消息的长度，offset 和 size 描述本片在消息中的范围。
            const auto total = little(p + 24, 4);
            const auto offset = little(p + 28, 4);
            const auto size = little(p + 32, 4);

            // 先核对标识、版本、头长和保留位，防止错误数据被当成长度使用。
            if (std::memcmp(p, "RBH1", 4) || little(p + 4, 2) != 1 ||
                little(p + 6, 2) != 40 || little(p + 36, 4) != 0)
                return false;
            // 通道 0 用于 JSON 控制消息，其余分片必须匹配当前订阅。
            if (channel == 0 ? format != 1 : (channel != channel_ || format != format_))
                return false;
            // 限制缓存大小，并检查 FIRST、LAST 标志是否与分片的实际位置一致。
            const auto limit = format == 1 ? 128u * 1024 : 2u * 1024 * 1024 + 512;
            if (total > limit || size == 0 || size > 65536 || offset + size > total ||
                flags > 3 || bool(flags & 1) != (offset == 0) ||
                bool(flags & 2) != (offset + size == total))
                return false;
            // 若分片正文尚未收齐，保留当前头及已有正文，等下一批字节。
            if (input_.size() - used < 40 + size) break;

            // 控制消息使用独立缓存，心跳插入图像分片之间时不会破坏图像。
            auto& msg = channel == 0 ? control_ : sample_;
            // 首片确定整条消息的序号和总长度，提前预留空间以减少内存分配。
            if (offset == 0) {
                if (!msg.data.empty() || sequence <= msg.sequence) return false;
                msg.sequence = sequence;
                msg.total = total;
                msg.data.reserve(total);
            }
            // 每片必须从上一片结束处继续，防止丢片、重复或混入另一帧。
            if (msg.sequence != sequence || msg.total != total || offset != msg.data.size())
                return false;
            msg.data.insert(msg.data.end(), p + 40, p + 40 + size);
            used += 40 + size;
            // 标志位 1 表示末片。回调完成后清空负载，复用已分配的空间。
            if (flags & 2) {
                if (!handle(channel, msg.data)) return false;
                msg.data.clear();
            }
        }
        // 仅移除已处理的完整分片，留下不足一个头或正文未收齐的部分。
        input_.erase(input_.begin(), input_.begin() + used);
        return true;
    }
};

}  // namespace robobaton
