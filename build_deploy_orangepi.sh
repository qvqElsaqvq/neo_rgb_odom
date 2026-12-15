#!/usr/bin/env bash
# 沿用 OpenVinsWrapper 的 SSH 别名、交叉工具链和 Jammy sysroot。
set -euo pipefail
cd -- "$(dirname -- "$0")"
project=$(pwd -P)
work="$project/build-orangepi-arm64"
board=${ORANGE_PI_TARGET:-orangepi}
jobs=${ARM64_BUILD_JOBS:-2}
mode=${1:-deploy}
case "$mode" in
    --help|-h) echo "bash build_deploy_orangepi.sh [--build-only | --package-only]"; exit 0 ;;
    deploy|--build-only|--package-only) ;;
    *) echo "参数错误，使用 --help" >&2; exit 2 ;;
esac
fail() { echo "错误：$*" >&2; exit 1; }
[[ $board =~ ^[a-zA-Z0-9_.@-]+$ && $board != -* ]] || fail "请使用 SSH 别名或 user@IPv4"
[[ $jobs =~ ^[1-9][0-9]*$ ]] || fail "ARM64_BUILD_JOBS 应为正整数"
for cmd in cmake aarch64-linux-gnu-g++ aarch64-linux-gnu-readelf flock; do
    command -v "$cmd" >/dev/null || fail "主机缺少 $cmd，见 README.md"
done
mkdir -p "$work"
exec 9>"$work/build.lock"
flock 9
export LC_ALL=C
export ARM64_SYSROOT=${ARM64_SYSROOT:-$HOME/arm64-sysroot-jammy}
lib="$ARM64_SYSROOT/usr/lib/aarch64-linux-gnu"
[[ -d $lib ]] || fail "找不到 ARM64_SYSROOT 下的 $lib"
[[ -f $lib/libcurl.so && -f $lib/libjson-c.so ]] || fail "请在 ARM64 sysroot 内安装 libcurl4-openssl-dev 和 libjson-c-dev"
# 优先复用先前 OpenVINS 已编译好的 ARM64 OpenCV，也支持发行版的 OpenCV。
if [[ -z ${ARM64_OPENCV_PREFIX:-} ]]; then
    previous="$HOME/OpenVinsWrapper/build-orangepi-arm64/deps/opencv-4.14.0"
    if [[ -f "$previous/lib/libopencv_core.so" ]]; then
        ARM64_OPENCV_PREFIX=$previous
    else
        ARM64_OPENCV_PREFIX="$ARM64_SYSROOT/usr"
    fi
fi
export ARM64_OPENCV_PREFIX
export ARM64_OPENCV_LIB="$ARM64_OPENCV_PREFIX/lib"
if [[ -f $ARM64_OPENCV_LIB/aarch64-linux-gnu/libopencv_core.so ]]; then
    ARM64_OPENCV_LIB="$ARM64_OPENCV_LIB/aarch64-linux-gnu"
fi
# 主机只读取目标文件的 ELF 信息，防止混入 x86_64 库。
check_arm() {
    local header
    header=$(aarch64-linux-gnu-readelf -h "$1")
    grep -Eq 'Machine:.*AArch64' <<<"$header" || fail "文件不是 AArch64 架构：$1"
}
for module in core imgcodecs imgproc; do
    file="$ARM64_OPENCV_LIB/libopencv_$module.so"
    [[ -f $file ]] || fail "找不到 $file，请设置 ARM64_OPENCV_PREFIX 或安装 ARM64 OpenCV 开发包"
    check_arm "$file"
done
check_arm "$lib/libcurl.so"
check_arm "$lib/libjson-c.so"
echo "[1/3] ARM64 交叉编译，OpenCV 位于 $ARM64_OPENCV_PREFIX"
cmake -S . -B "$work/build" -DCMAKE_TOOLCHAIN_FILE="$project/cmake/orangepi.cmake" \
    -DCMAKE_BUILD_TYPE=Release -DNEO_LOCAL_VIEWER=OFF
cmake --build "$work/build" --parallel "$jobs"
program="$work/build/neo_rgb_odom"
check_arm "$program"
echo "AArch64: $program"
if [[ $mode == --build-only ]]; then exit 0; fi

stage=$(mktemp -d /tmp/neo-package.XXXXXXXX)
socket="$stage/ssh"
options=(-o ConnectTimeout=10 -o ControlMaster=auto -o ControlPersist=30 -o "ControlPath=$socket")
cleanup() {
    if [[ -S $socket ]]; then ssh -S "$socket" -O exit "$board" >/dev/null 2>&1 || true; fi
    rm -rf -- "$stage"
}
trap cleanup EXIT
echo "[2/3] 打包程序、配置、调试工具及 ARM64 依赖"
mkdir -p "$stage/app/lib" "$stage/app/tools"
cp "$program" run_neo_rgb_odom.sh "$stage/app/"
chmod +x "$stage/app/run_neo_rgb_odom.sh"
cp -r config "$stage/app/"
cp tools/*.{py,js,html,sh} "$stage/app/tools/"
dirs=("$ARM64_OPENCV_LIB" "$lib" "$ARM64_SYSROOT/lib/aarch64-linux-gnu"
      "$lib/blas" "$lib/lapack" "$lib/openblas-pthread" "$lib/openblas-serial" "$lib/openblas-openmp" "$ARM64_SYSROOT/usr/local/lib"
      "$ARM64_SYSROOT/usr/lib" "$ARM64_SYSROOT/lib" /usr/aarch64-linux-gnu/lib)
# 递归解析 NEEDED，按 SONAME 复制真实文件。glibc 与动态加载器使用板端版本。
queue=("$program")
for ((i=0; i<${#queue[@]}; i++)); do
    deps=$(aarch64-linux-gnu-readelf -dW "${queue[i]}" | awk -F'[][]' '/NEEDED/{print $2}')
    while read -r soname; do
        case "$soname" in
            ''|ld-linux-aarch64.so.*|libc.so.*|libm.so.*|libmvec.so.*|libdl.so.*|libpthread.so.*|librt.so.*|libresolv.so.*|libutil.so.*|libanl.so.*) continue ;;
            */*) fail "依赖包含绝对路径：$soname" ;;
        esac
        output="$stage/app/lib/$soname"
        [[ -e $output ]] && continue
        for dir in "${dirs[@]}"; do
            [[ -f "$dir/$soname" ]] || continue
            check_arm "$dir/$soname"
            cp -L "$dir/$soname" "$output"
            queue+=("$output")
            break
        done
        [[ -e $output ]] || fail "缺少 $soname，依赖方为 ${queue[i]}，请检查 ARM64 sysroot"
    done <<<"$deps"
done
tar -C "$stage/app" -czf "$stage/neo-arm64.tar.gz" .
cp "$stage/neo-arm64.tar.gz" "$work/"
if [[ $mode == --package-only ]]; then echo "$work/neo-arm64.tar.gz"; exit 0; fi

echo "[3/3] 上传到 $board 并检查目标动态链接库"
id="$(date -u +%Y%m%dT%H%M%SZ)-${stage##*.}"
base=.neo-rgb-odom
ssh -T "${options[@]}" "$board" 'bash -s' <<'PREPARE'
set -eu
test "$(uname -m)" = aarch64 || { echo "需要 64 位 ARM Linux" >&2; exit 1; }
command -v python3 >/dev/null || { echo "板端需要 python3" >&2; exit 1; }
entry="$HOME/run_neo_rgb_odom.sh"
if [[ -e $entry || -L $entry ]] && [[ $(readlink "$entry" || true) != "$HOME/.neo-rgb-odom/current/run_neo_rgb_odom.sh" ]]; then
    echo "检测到已有同名入口 $entry，停止部署以免覆盖。" >&2
    exit 1
fi
mkdir -p "$HOME/.neo-rgb-odom/releases"
PREPARE
scp "${options[@]}" "$stage/neo-arm64.tar.gz" "$board:$base/$id.tar.gz"
ssh -T "${options[@]}" "$board" "bash -s -- '$id'" <<'INSTALL'
set -euo pipefail
base="$HOME/.neo-rgb-odom"
release="$base/releases/$1"
archive="$base/$1.tar.gz"
trap 'rm -f "$archive"' EXIT
mkdir "$release"
tar -xzf "$archive" -C "$release"
report=$(LD_LIBRARY_PATH="$release/lib" LC_ALL=C ldd "$release/neo_rgb_odom" 2>&1) || { echo "$report"; exit 1; }
if grep -q 'not found' <<<"$report"; then echo "$report"; exit 1; fi
# 通过检查后再切换版本。已有运行进程仍在自己的版本目录内工作。
ln -s "$release" "$base/next-$1"
mv -Tf "$base/next-$1" "$base/current"
ln -s "$base/current/run_neo_rgb_odom.sh" "$base/start-$1"
mv -Tf "$base/start-$1" "$HOME/run_neo_rgb_odom.sh"
echo "已安装 $release"
INSTALL
echo "启动录制和网页转发：ssh -t -o ExitOnForwardFailure=yes -L 127.0.0.1:8765:127.0.0.1:8765 $board ./run_neo_rgb_odom.sh"
