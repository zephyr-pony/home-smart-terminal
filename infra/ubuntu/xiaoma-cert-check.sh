#!/bin/bash
# 检查 https://xiaoma.tail8025f9.ts.net 的证书还能用多久。
#
# 为什么要这个：Serve 的证书由 tailscaled 自己申请、自己续（通常到期前一个月）。
# 但它只有一条路能续成功——连得上 Tailscale 控制面、并且管理后台的 HTTPS 没关。
# 这两件事坏了都是**静默**的：机器照跑，直到某天外部浏览器和手机开局就报证书错误，
# 而那时候通常已经在外地，最不方便查。
#
# 所以这里只做一件事：每周读一次到期时间，快到了就推手机。**不自动续签**——
# 我们自己去续会和 tailscaled 抢同一个文件，续成功了它也可能不重新加载，
# 反而给出「已经好了」的假象。兜底只负责让人知道。
#
# 退出码：0 正常；1 快到期/读不到（systemd 那边也会标记失败，方便事后翻记录）。
set -u

NAME=${CERT_NAME:-xiaoma.tail8025f9.ts.net}
CERT=${CERT_PATH:-/var/lib/tailscale/certs/$NAME.crt}
WARN_DAYS=${CERT_WARN_DAYS:-21}
ALERT=${ALERT:-/usr/local/bin/xiaoma-alert}

log() { echo "$(date '+%F %T') $*"; }

notify() {
    # 告警发不出去不能反过来把这次检查搞成另一个失败原因；理由写日志里
    if [ -x "$ALERT" ]; then
        "$ALERT" "$1" "$2" || log "（告警没发出去，看 xiaoma-alert.sh）"
    else
        log "（没有 $ALERT，只写日志）"
    fi
}

if [ ! -r "$CERT" ]; then
    log "读不到 $CERT"
    notify "Tailscale 证书读不到" "服务器上找不到 $CERT，https://$NAME 可能已经打不开了。"
    exit 1
fi

end=$(openssl x509 -in "$CERT" -noout -enddate 2>/dev/null | cut -d= -f2)
if [ -z "$end" ]; then
    log "解析不了 $CERT 的到期时间"
    notify "Tailscale 证书读不懂" "openssl 解析不了 $CERT，https://$NAME 的状态未知。"
    exit 1
fi

end_ts=$(date -d "$end" +%s 2>/dev/null)
if [ -z "$end_ts" ]; then
    log "转换不了到期时间：$end"
    exit 1
fi
days=$(( (end_ts - $(date +%s)) / 86400 ))

if [ "$days" -ge "$WARN_DAYS" ]; then
    log "证书还有 $days 天（到期 $end），正常"
    exit 0
fi

log "⚠️ 证书只剩 $days 天（到期 $end），自动续签看起来没成功"
notify "Tailscale 证书快到期" \
    "https://$NAME 的证书只剩 ${days} 天（$end）。tailscaled 本该自己续，没续上通常是管理后台的 HTTPS 证书开关被关了，或这台机器连不上控制面。到期后外部浏览器和手机会直接报证书错误。"
exit 1
