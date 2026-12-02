#!/bin/bash
# 在服务器上部署小马：拉最新代码 → 重建镜像 → 重建容器 → 健康检查（失败自动回滚）。
#
# 为什么要有它：以前从 Windows 用 git bundle + scp 一步步来，漏过步骤——
# 镜像重建了、容器没换（`up -d` 认为没变就不 recreate），跑的还是旧代码。
# 这里一条命令，步骤顺序固定，失败自己退回去。
#
# 用法（服务器上，root）：
#   sudo /opt/opencode-my/scripts/deploy_server.sh          # 有更新就部署，部署完自动评测
#   sudo /opt/opencode-my/scripts/deploy_server.sh --check  # 只看有没有更新，不动
#   sudo ... --build                                        # 只改了文档也重建镜像
#   sudo ... --force                                        # 工作区有改动也硬来（先 stash）
#   sudo ... --no-eval                                      # 部署后不跑准确率评测
#
# 环境变量：DEPLOY_PROXY（默认 http://127.0.0.1:10808）、REMOTE_URL、BRANCH、
#           HEALTH_TIMEOUT（默认 90 秒）、DEPLOY_LOG、
#           EVAL_ENABLE=0 跳过评测、EVAL_TIMEOUT（默认 900 秒）、EVAL_DIR。
#
# 为什么部署完要跑评测：改工具描述或编排的回归，pytest 拦不住——错的是模型的理解，
# 只有那 43 条固定输入能看出来（2026-11-29 就是它先抓到「取快递改到后天」被多问了
# 一句）。真模型约 4 分钟，结果存 `data/eval/`，和上一份一样就不留；**只告警不回滚**。
#
# 只部署小马（默认空间的那套 compose）。小智和 HA 是各自独立的项目
# （/opt/xiaozhi-server、data/homeassistant），改它们不在这里做。

set -uo pipefail

# 这个脚本会在运行中被自己 `git merge` 换掉，而 bash 是按字节偏移边读边执行的：
# 文件一换，它就从错位的地方接着读（2026-11-29 实测：健康检查打印完直接退出，
# 连返回码都是 0，后半段的评测一声不响没了）。所以先拷贝一份自己再执行——
# 副本不会变，仓库里那份照旧跟着新提交走。
if [ -z "${XIAOMA_DEPLOY_RUNNING:-}" ]; then
    running=${TMPDIR:-/tmp}/xiaoma-deploy-running.sh
    if ! cp "$0" "$running"; then
        echo "拷不出自己的副本：$running（临时目录不能写？）" >&2
        exit 1
    fi
    XIAOMA_DEPLOY_RUNNING=1 exec bash "$running" "$@"
fi

REPO=${REPO:-/opt/opencode-my}
BRANCH=${BRANCH:-master}
REMOTE_URL=${REMOTE_URL:-https://github.com/zephyr-pony/home-smart-terminal.git}
PROXY=${DEPLOY_PROXY:-http://127.0.0.1:10808}
HEALTH_URL=${HEALTH_URL:-http://127.0.0.1:8208/healthz}
HEALTH_TIMEOUT=${HEALTH_TIMEOUT:-90}
SERVICE=${SERVICE:-xiaoma}
LOG=${DEPLOY_LOG:-/var/log/xiaoma-deploy.log}
# 部署后评测：真模型 43 条，约 4 分钟。EVAL_ENABLE=0 或 --no-eval 跳过。
EVAL_ENABLE=${EVAL_ENABLE:-1}
EVAL_TIMEOUT=${EVAL_TIMEOUT:-900}
EVAL_DIR=${EVAL_DIR:-$REPO/data/eval}
EVAL_CONTAINER_DIR=${EVAL_CONTAINER_DIR:-/data/eval}

MODE=deploy
FORCE=0
FORCE_BUILD=0
for arg in "$@"; do
    case "$arg" in
        --check) MODE=check ;;
        --build) FORCE_BUILD=1 ;;
        --force) FORCE=1 ;;
        --no-eval) EVAL_ENABLE=0 ;;
        -h|--help) sed -n '2,/^$/p' "$0"; exit 0 ;;
        *) echo "不认识的参数：$arg（--check / --build / --force / --no-eval）" >&2; exit 2 ;;
    esac
done

# 日志：root 跑就写 /var/log，否则写仓库根目录（log 里不含密钥）
log() {
    printf '%s %s\n' "$(date '+%F %T')" "$*"
    printf '%s %s\n' "$(date '+%F %T')" "$*" >>"$LOG" 2>/dev/null || true
}
die() { log "❌ $*"; exit 1; }

[ -d "$REPO/.git" ] || die "不是 git 仓库：$REPO"
cd "$REPO" || die "进不去 $REPO"

# 同一个仓库同时只允许一个部署在跑。锁放在仓库外面：
# 放仓库里会出现在 git status 里，把「工作区必须干净」这条自己判成脏。
LOCK=${DEPLOY_LOCK:-/run/lock/xiaoma-deploy.lock}
mkdir -p "$(dirname "$LOCK")" 2>/dev/null || LOCK=/tmp/xiaoma-deploy.lock
exec 9>"$LOCK" || die "建不了锁文件 $LOCK"
flock -n 9 || die "已经有一个部署在跑（$LOCK 被占用）"

# git 走 xray：服务器直连 GitHub 不通，代理可用就用，不可用就退回直连
git_net=()
if curl -s -x "$PROXY" -o /dev/null --max-time 5 https://github.com/ 2>/dev/null; then
    git_net=(-c "http.proxy=$PROXY")
fi

log "=== 拉取 $REMOTE_URL（$BRANCH）重试 ${#git_net[@]} 个代理设置 ==="
git "${git_net[@]}" fetch --prune "$REMOTE_URL" "$BRANCH" >/dev/null 2>&1 \
    || die "拉取失败：检查网络或 $PROXY"
NEW=$(git rev-parse FETCH_HEAD) || die "拿不到 FETCH_HEAD"
OLD=$(git rev-parse HEAD)

if [ "$OLD" = "$NEW" ]; then
    log "✅ 已是最新：$(git log -1 --format='%h %s')"
    exit 0
fi

log "--- 待部署 ---"
git log --oneline --no-decorate "$OLD..$NEW" | sed 's/^/    /' | tee -a "$LOG" >/dev/null
git log --oneline --no-decorate "$OLD..$NEW" | sed 's/^/  /'

[ "$MODE" = "check" ] && { log "（--check：只看不部署）"; exit 0; }

# 工作区必须干净：有手改就停下，别让 ff 合并把改动顶掉
if [ -n "$(git status --porcelain)" ]; then
    if [ "$FORCE" = "1" ]; then
        log "⚠️ 工作区有改动，--force：先 stash（可用 git stash list 取回）"
        git stash push -u -m "deploy-$(date +%Y%m%d-%H%M%S)" >/dev/null || die "stash 失败"
    else
        git status --short | sed 's/^/  /'
        die "工作区有未提交的改动，先处理掉（或用 --force 让脚本 stash）"
    fi
fi

log "=== 合并代码 $OLD -> $NEW ==="
git merge --ff-only "$NEW" >/dev/null 2>&1 || die "不是快进合并，手动处理后再来"

# 要不要重建：只有文档/测试变了就不用（镜像里虽然有，但不影响运行）
needs_build=1
if [ "$FORCE_BUILD" = "0" ]; then
    changed=$(git diff --name-only "$OLD..$NEW")
    if [ -n "$changed" ] && ! printf '%s\n' "$changed" \
            | grep -vqE '^(docs/|tests/|\.github/)|\.md$'; then
        needs_build=0
    fi
fi

if [ "$needs_build" = "0" ]; then
    log "=== 只有文档/测试变了，不重建、不重启 ==="
    log "✅ 代码已更新到 $(git log -1 --format='%h %s')"
    exit 0
fi

# 记下当前镜像，失败时用它退回去（重建只要 30 秒，退镜像只要几秒）
PREV_IMAGE=$(docker image inspect "$SERVICE:local" --format '{{.Id}}' 2>/dev/null || true)
[ -n "$PREV_IMAGE" ] && docker tag "$PREV_IMAGE" "$SERVICE:rollback" >/dev/null 2>&1 || true

health() {
    local deadline=$((SECONDS + HEALTH_TIMEOUT))
    while [ $SECONDS -lt $deadline ]; do
        if curl -s -o /dev/null --max-time 3 "$HEALTH_URL"; then
            return 0
        fi
        sleep 2
    done
    return 1
}

rollback() {
    log "❌ $1 —— 回滚到 $OLD"
    git reset --hard "$OLD" >/dev/null 2>&1
    if [ -n "$PREV_IMAGE" ]; then
        docker tag "$SERVICE:rollback" "$SERVICE:local" >/dev/null 2>&1 || true
    fi
    docker compose up -d --force-recreate --no-deps "$SERVICE" >/dev/null 2>&1 || true
    if health; then
        log "↩️ 已回滚，服务恢复（健康检查通过）"
    else
        log "🔥 回滚后仍然不健康，需要人工介入"
    fi
    exit 1
}

# 部署后评测：真模型跑那 43 条固定输入，和上一份比。
# **只告警不回滚**：走到这里服务已经健康了，为一次模型抖动把整套退回去不划算。
run_eval() {
    if [ "$EVAL_ENABLE" != "1" ]; then
        log "（--no-eval / EVAL_ENABLE=0：跳过部署后评测）"
        return 0
    fi

    local sha stamp name prev out decision score summary
    sha=$(git rev-parse --short HEAD)
    stamp=$(date '+%Y%m%d-%H%M')
    name="deploy-$sha-$stamp.json"
    out=${TMPDIR:-/tmp}/xiaoma-eval-$$.txt
    mkdir -p "$EVAL_DIR" 2>/dev/null || true

    log "=== 部署后评测（真模型 43 条，约 4 分钟；--no-eval 可跳过）==="
    # 评测脚本自己关掉了对话记录和思考日志（见 eval_accuracy.py 开头），
    # 否则 43 句测试话会进 dialogue.db，当晚的画像提炼会拿它当原料。
    timeout "$EVAL_TIMEOUT" docker exec "$SERVICE" \
        python3 /app/scripts/eval_accuracy.py --json "$EVAL_CONTAINER_DIR/$name" \
        >"$out" 2>&1
    # 全量输出 90 行，其中大部分是「这条过了」；只念失败的和统计
    grep -vE '^✅ |^🛠 ' "$out" | sed 's/^/    /' || true

    if ! docker exec "$SERVICE" test -s "$EVAL_CONTAINER_DIR/$name"; then
        log "⚠️ 评测没跑出结果（超时或报错，看上面）；服务不受影响"
        rm -f "$out"
        return 0
    fi
    if ! docker cp "$SERVICE:$EVAL_CONTAINER_DIR/$name" "$EVAL_DIR/$name" >/dev/null 2>&1; then
        log "⚠️ 结果拷不出来：$EVAL_CONTAINER_DIR/$name"
        rm -f "$out"
        return 0
    fi

    # 基线 = data/eval 里除了这份以外最新的一份（手跑的 server-*.json 也算）
    prev=$(ls -1t "$EVAL_DIR"/*.json 2>/dev/null | grep -vF "/$name" | head -1)
    if [ -z "$prev" ]; then
        summary=$(python3 -c "
import json, sys
d = json.load(open(sys.argv[1], encoding='utf-8'))
s = d['summary']
print('%d/%d' % (s['passed'], s['scored']))
" "$EVAL_DIR/$name" 2>/dev/null || echo '?')
        log "📊 第一份评测结果（$summary），留作基线：$EVAL_DIR/$name"
        rm -f "$out"
        return 0
    fi

    python3 "$REPO/scripts/eval_deploy.py" "$prev" "$EVAL_DIR/$name" >"$out" 2>&1
    decision=$(tail -1 "$out")
    # 日志里只留能回看的一行：分数是涨还是跌，比「有变化」有用
    score=$(grep -m1 '计分通过' "$out" | sed 's/^[[:space:]]*//')
    [ -n "$score" ] || score="计分通过（读不出）"
    case "$decision" in
        KEEP|DROP)
            sed '$d' "$out" | sed 's/^/    /'
            ;;
        *)
            # 比不了（文件读不懂之类）：报错原文留给人看，结果文件不删
            sed 's/^/    /' "$out"
            ;;
    esac
    case "$decision" in
        KEEP)
            log "📊 $score —— 和 $(basename "$prev") 比有变化，结果已留：$EVAL_DIR/$name"
            ;;
        DROP)
            # 和上一份一模一样就不留：每次部署攒一个几乎相同的文件，反而看不出哪次真的不同
            rm -f "$EVAL_DIR/$name"
            docker exec "$SERVICE" rm -f "$EVAL_CONTAINER_DIR/$name" >/dev/null 2>&1 || true
            log "📊 $score —— 和 $(basename "$prev") 一致，不留新文件"
            ;;
        *)
            log "⚠️ 和 $(basename "$prev") 比不了，结果已留：$EVAL_DIR/$name"
            ;;
    esac
    rm -f "$out"
    return 0
}

if [ "$needs_build" = "1" ]; then
    log "=== 重建镜像 ==="
    # 构建输出同时写日志：apt/pip 卡住时至少要能看见卡在哪一层，
    # 而不是「25 分钟没有任何输出」（2026-12-02 踩到）
    BUILD_LOG="${LOG}.build"
    if ! docker compose build "$SERVICE" --progress=plain 2>&1 \
            | tee "$BUILD_LOG" | tail -5 | sed 's/^/    /'; then
        log "构建输出：$BUILD_LOG（最后几行）"
        tail -20 "$BUILD_LOG" | sed 's/^/    /' >> "$LOG"
        rollback "镜像构建失败"
    fi
fi

log "=== 重建容器（$SERVICE）==="
docker compose up -d --force-recreate --no-deps "$SERVICE" 2>&1 | tail -3 | sed 's/^/    /' \
    || rollback "容器起不来"

if health; then
    log "✅ 部署完成：$(git log -1 --format='%h %s')，健康检查通过"
else
    rollback "健康检查 ${HEALTH_TIMEOUT}s 内没通过"
fi

# 评测是观测，不算部署步骤：它失败不影响这次部署的结果
run_eval
