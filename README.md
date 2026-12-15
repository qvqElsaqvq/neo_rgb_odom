# RoboBaton Neo 彩色图像和位姿调试

适用于 Ubuntu 电脑和运行 64 位 Linux 的香橙派 Zero 3W。保留 C++17 的 NeoClient、RGB 图像回调和位姿回调。仅订阅 color 和 odometry，不依赖 ROS。板端无需显示器、GTK、Python OpenCV 或 FFmpeg。

## 日常使用

在电脑解压到一个新目录，进入含 CMakeLists.txt 的 neo_rgb_odom 目录。第一次使用先看下方的环境准备。将 Neo 的 Type-C 接入香橙派，确保**香橙派**能访问 config/neo.yaml 中的 origin。电脑通过 SSH 连接香橙派。

1. 启动 Neo 的 VIO 并完成初始化。已配置 VIO 开机自启时无需每次手动操作。关闭其他全彩订阅、灰度流、深度和带图像的 TF 录制。
2. 在电脑执行下列两条命令。第一条仅在更改程序、配置或调试工具后需要重跑，第二条用于每次启动。

```bash
bash build_deploy_orangepi.sh
ssh -t -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 orangepi ./run_neo_rgb_odom.sh
```

3. 等终端打印 Session 和 Live 后，在电脑打开 [实时调试页](http://127.0.0.1:8765)。左侧可以旋转、缩放和切换 3D、XY、XZ、YZ，右侧显示彩图、位置和四元数。网页约每 100 ms 刷新，慢连接会跳过中间预览帧。录制独立进行，关闭浏览器不影响保存。
4. 保持上面的 SSH 终端连接。结束时在该终端按 Ctrl+C，等待保存条数打印并返回命令行，最后一个 AVI 分段才会写好索引。直接断电可能留下 .avi.part。不要在同一台板子上重复启动两个采集程序。

## 首次环境准备

沿用 OpenVINS 的 SSH 主机别名 orangepi、交叉工具链和已有 ARM64 Jammy sysroot。以下准备命令均在电脑执行。SSH 信息应显示 aarch64、Python 3.8 或更新版，以及足够的可用空间。sysroot 架构应显示 arm64。

```bash
ssh orangepi 'uname -m; python3 --version; df -h "$HOME"'
sudo apt install cmake g++-aarch64-linux-gnu binutils-aarch64-linux-gnu openssh-client
export ARM64_SYSROOT="$HOME/arm64-sysroot-jammy"
sudo chroot "$ARM64_SYSROOT" dpkg --print-architecture
```

已有的 OpenVINS 环境通常只需要在 **ARM64 sysroot 内**补齐 curl 和 json-c 开发包。下列命令要求已有可联网、能通过 QEMU 运行 ARM64 程序的 chroot。单独在电脑安装 x86 版本无法补齐 ARM64 依赖。

```bash
sudo chroot "$ARM64_SYSROOT" apt-get update
sudo chroot "$ARM64_SYSROOT" apt-get install -y libcurl4-openssl-dev libjson-c-dev
```

脚本优先复用 ~/OpenVinsWrapper/build-orangepi-arm64/deps/opencv-4.14.0 下的 ARM64 OpenCV，共享库至少需包含 core、imgproc、imgcodecs，并支持 JPEG。原工程已改名时可以设置安装前缀，路径下应有 include/opencv4 和 lib。

```bash
export ARM64_OPENCV_PREFIX="$HOME/vins_sensor_manager/build-orangepi-arm64/deps/opencv-4.14.0"
```

没有上述 OpenCV 时，可改用 Jammy 自带的 ARM64 开发包。此时执行下列命令并使用 sysroot 的 usr 作为前缀。

```bash
sudo chroot "$ARM64_SYSROOT" apt-get install -y libopencv-core-dev libopencv-imgproc-dev libopencv-imgcodecs-dev
export ARM64_OPENCV_PREFIX="$ARM64_SYSROOT/usr"
```

宿主机交叉工具链、sysroot 和板端需兼容，建议沿用之前成功部署 OpenVINS 的组合。未使用 SSH 别名时，可用 ORANGE_PI_TARGET=root@实际地址 指定部署目标，同时替换其他命令中的 orangepi。ARM64_BUILD_JOBS 默认为 2。

## 部署过程和启动选项

- `bash build_deploy_orangepi.sh --build-only` 只生成 build-orangepi-arm64/build/neo_rgb_odom。
- `bash build_deploy_orangepi.sh --package-only` 还会生成 build-orangepi-arm64/neo-arm64.tar.gz，不连接板子。
- 不加选项时，检查 ARM64 ELF，递归打包依赖、config 和 tools，经 SCP 上传到板端用户家目录下的 .neo-rgb-odom/releases。板端 ldd 检查通过后才切换 current 和启动入口。glibc 及加载器由板端提供。出现 GLIBC 版本不匹配时请改用与板端兼容的工具链和 sysroot，勿覆盖系统库。
- 旧版本保留在 releases 下，调试数据独立放在 ~/neo_debug_runs。可用 `ssh orangepi 'du -sh ~/.neo-rgb-odom/releases/* ~/neo_debug_runs'` 检查空间。配置建议在电脑修改后重新部署。
- 脚本不更改板端网络、VIO 或自启服务。默认向 Neo 提交彩色编码设置 MJPEG、30 fps、质量 80。设备上其他客户端也会受到该编码设置影响。

以下为**板端**可选入口，每次只运行一种。指定存储目录、配置文件时建议使用绝对路径。

```bash
~/run_neo_rgb_odom.sh
~/run_neo_rgb_odom.sh --no-video
~/run_neo_rgb_odom.sh --no-web --data /mnt/data/neo_debug_runs
~/run_neo_rgb_odom.sh --port 8767 --config "$HOME/.neo-rgb-odom/current/config/neo.yaml"
~/run_neo_rgb_odom.sh --plain
```

默认保存 JPEG、位姿和 AVI 并提供网页。--no-video 关闭 AVI，--no-web 关闭网页，--plain 仅接收并逐条打印位姿，不开启录制或网页。录制时终端每秒报告 RGB fps 和有效位姿 Hz，位姿仍按原频率记录。

若已在板端启动服务，可在电脑另开终端执行 `bash tools/tunnel.sh orangepi 8765 8765` 建立转发。两个端口依次为电脑和板端端口。若 OpenVINS 占用了板端的 8765，请用 --port 8767 并将转发的目标端口改为 8767。若终端提示网页启动失败，录制仍会继续。

## 会话内容

每次启动生成 ~/neo_debug_runs/run_日期时间Z，使用 UTC 时间。以 root 登录时位于 /root/neo_debug_runs。

| 文件 | 用途 |
| --- | --- |
| frames/frame_*.jpg | 保存设备发送的 MJPEG 中的完整彩色 JPEG，无二次压缩 |
| frames.csv | 会话帧号、接收时间、文件名、尺寸、设备源序号和时间戳 |
| poses.csv | 每条有效位姿的时间、位置 px py pz（米）、四元数 qx qy qz qw、源序号 |
| color_0001.avi 等 | MJPEG 视频，约 60 秒或 512 MiB 分段，按每段实测平均帧率播放 |
| meta.json 和 status.json | 数据格式、保存数量、队列丢弃数、结束状态和写盘错误 |

设备的两路 source_seq 独立计数。stamp_ns 是设备时间戳，缺失时留空。host_mono_ns 是板端收到完整消息时的单调时间。camera_t 为相对开始录制的板端秒数，两张表共用此时间轴。网页按接收时刻各取最近一条历史记录，不插值，显示的时间差来自设备时间戳。同步分析请使用两路有效 stamp_ns，不要按序号或 AVI 帧号直接配对。位姿为 IMU 在 Neo 局部世界系中的估计，四元数表示从 IMU 到世界系的旋转。空位姿会跳过。

JPEG 和 AVI 同时写入约占两份图像空间。以平均每帧 100 KiB、30 fps 为例，约需 352 MiB/分钟。可用 --no-video 减少开销。磁盘可用空间低于 512 MiB 时，C++ 记录线程在下一次空间检查停止写入，接收继续。视频收尾仍需要额外空间。队列满时会丢弃待记录的新样本，见 status.json 中的 dropped_frames 和 dropped_poses，二者不统计设备端丢帧。实时轨迹保留最近 10000 条位姿，完整数据请在电脑回放。

## 电脑离线回放与导出

先正常停止板端采集。回到电脑工程根目录，拉取默认目录下最新会话并打开 [离线回放页](http://127.0.0.1:8766)。

```bash
bash tools/fetch_run.sh orangepi latest ./replays
python3 tools/remote_debug.py --data ./replays --latest --replay --port 8766
```

如果录制到自定义位置，把 latest 换成终端打印的完整会话路径。拉取脚本会打印精确回放命令。电脑中有多个会话时，也可将 --data 指向具体会话目录并去掉 --latest。回放每个 CSV 默认最多 100 万行，长记录可在内存充足的电脑上调整 --max-replay-rows。

时间轴可拖动、暂停和变速。需要导出左右并排的轨迹和彩色图像 MP4 时，在电脑安装 `sudo apt install ffmpeg`，重新启动回放，展开“导出视频”选择范围、倍率、分辨率和帧率。导出期间保持浏览器页面和回放服务打开。板端 AVI 只含相机画面，导出 MP4 另外叠加调试信息。

## 保留的电脑端开发方式

电脑端默认启用 highgui 并显示 image 窗口。已有自编译 OpenCV 4 时可省略 libopencv-dev。无桌面时配置 CMake 加 -DNEO_LOCAL_VIEWER=OFF。

```bash
sudo apt install build-essential cmake pkg-config libcurl4-openssl-dev libjson-c-dev libopencv-dev
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DNEO_LOCAL_VIEWER=ON
cmake --build build -j4
./build/neo_rgb_odom config/neo.yaml
```

- src/main.cpp 的 onImage 中 `cv::Mat rgb = frame.rgb;` 仍为宽 1080、高 1280 的 CV_8UC3，通道顺序 RGB。用于 imshow 时转换为 BGR。frame.jpeg 是同帧压缩数据，按只读方式使用。onOdometry 仍在独立线程处理。二次开发时，把共用逻辑放到录制分支的 return 之前。
- src/neo_client.cpp 负责两条连接，src/rbh1.hpp 负责分片重组。include/recorder.hpp 和 src/recorder.cpp 负责异步写盘。tools/capture.py 负责启动接收器、网页和视频封装，tools/avi.py 直接复用 JPEG。单独给 C++ 程序传 --record 新目录时仅保存图像和位姿索引。电脑需要完整调试流程时执行 `bash run_neo_rgb_odom.sh`，用 build 目录里的程序。
- 网络中断会结束两路订阅。若报 HTTP 409，在板端用 `curl -sS http://192.168.11.1/api/color/config` 检查 available_fps，地址按实际替换。VIO 开启时彩色最高 30 fps，开启深度、灰度或 TF 图像录制会限制到 5 fps。网页直接读取板端会话，不再向 Neo 申请另一条彩色流。若位姿频率持续为 0，检查模块的 VIO 运行与初始化状态。
- 验证范围包括电脑有窗口和无窗口版本编译、ARM64 交叉编译、QEMU 下模拟 RBH1 输入、浏览器回放和视频解码。本机测试不代表香橙派的实际帧率，请以终端统计和 status.json 为准。

[官方 C++ 示例](https://hessian-matrix.github.io/RoboBaton_Neo_docs/zh/docs/sdk-cpp.html) · [图像并发与帧率](https://hessian-matrix.github.io/RoboBaton_Neo_docs/docs/imaging.html) · [录制与数据管理](https://hessian-matrix.github.io/RoboBaton_Neo_docs/docs/recording.html) · [实时轨迹](https://hessian-matrix.github.io/RoboBaton_Neo_docs/docs/positioning.html)
