#!/usr/bin/env bash
# 拉上游、按顺序打补丁。
#
# 为什么要有这个脚本：补丁是在一个**固定的上游提交**上生成的，上游还在动，
# 手工照着 README 一步步敲容易漏（尤其 reconnect-audio.patch 必须最后打）。
# 这里把「克隆 → 切提交 → 按顺序打 → 提醒去 menuconfig」固化下来。
#
#   bash infra/device-firmware/apply.sh              # 拉到 ./xiaozhi-esp32
#   DIR=/path/to/repo bash infra/device-firmware/apply.sh
#   DRY_RUN=1 bash ...                               # 只试打，不落盘
set -euo pipefail

BASE="${BASE:-92d400d}"          # 补丁生成时的上游提交
UPSTREAM="${UPSTREAM:-https://github.com/78/xiaozhi-esp32.git}"
DIR="${DIR:-./xiaozhi-esp32}"
HERE="$(cd "$(dirname "$0")" && pwd)"

PATCHES=(
  keepalive.patch
  dashboard.patch
  wakewords.patch
  reconnect-audio.patch          # 必须最后：它是前三份都打上之后的状态
)

if [ ! -d "$DIR/.git" ]; then
  echo "== 克隆上游到 $DIR"
  git clone --quiet "$UPSTREAM" "$DIR"
fi

cd "$DIR"
echo "== 切到 $BASE"
git fetch --quiet origin "$BASE" 2>/dev/null || true
git checkout --quiet "$BASE"

if [ -n "$(git status --porcelain)" ]; then
  echo "工作区不干净（$DIR），先 stash 或换个目录；什么都没有改会更安全" >&2
  exit 1
fi

for name in "${PATCHES[@]}"; do
  echo "== 打 $name"
  if [ "${DRY_RUN:-0}" = "1" ]; then
    git apply --check --whitespace=nowarn "$HERE/$name"
  else
    git apply --whitespace=nowarn "$HERE/$name"
  fi
done

if [ "${DRY_RUN:-0}" = "1" ]; then
  echo "试打通过（未落盘）。"
  exit 0
fi

cat <<'EOF'

打完了。接下来必须做的：
  1. idf.py set-target esp32s3
  2. idf.py menuconfig —— 照 infra/device-firmware/sdkconfig.fragment 填：
     板型 LCKFB SZPI ESP32-S3、MultiNet「小马」、待机屏地址和 DISPLAY_TOKEN
     （地址/令牌填自己的，别提交 sdkconfig）
  3. idf.py build / idf.py -p <串口> flash

补丁只保证在 $BASE 上干净应用；上游更新后先 DRY_RUN=1 试一遍。
EOF
