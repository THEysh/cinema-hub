#!/bin/sh
# 第三方容器内常驻进程：把 TMDB 域名指向当前探测通过的 IP
# 目前给 Jellyfin（.NET，改不了进程内 DNS）这个容器用。
#
# 为什么需要它：
#   finder 能在**进程内**替换 DNS 解析（tools/tmdb_net.py 给 getaddrinfo 打补丁），
#   但第三方镜像改不了代码，只能靠 /etc/hosts。而 compose 的 extra_hosts 是
#   **容器启动时写死的**：CloudFront 边缘 IP 一换就失效，只能改 compose 重启 ——
#   手动，而且往往要等到「刮不出海报 / 简介空着」才发现。
#   这里改成从 finder 的探测结果同步，IP 变了自动跟上。
#
# 数据来源：
#   finder 的 tmdb_net.py 每 6 小时探测一轮（IP 源 = CheckTMDB 每日 hosts +
#   AWS ip-ranges 兜底），把可用 IP 写进 data/.finder/tmdb_hosts.list。
#   本脚本只读那个纯文本文件，不解析 JSON —— 这些镜像里不一定有 jq/python。
#
# 用法（docker-compose 里，挂在 /tmdb-hosts-sync.sh）：
#   Jellyfin     entrypoint: ["/bin/sh","-c","sh /tmdb-hosts-sync.sh & exec /init"]
#   ★ 一律 `&` 不能 `&&`：同步脚本自己挂了也绝不能拦住主程序启动。

LIST=${TMDB_HOSTS_LIST:-/finder-state/tmdb_hosts.list}
# 目标 hosts 文件也做成可覆盖：调试时可以指向 /tmp 里的副本，
# 不会把正在跑的容器的解析改坏
HOSTS=${TMDB_HOSTS_FILE:-/etc/hosts}
BEGIN='# >>> finder-tmdb'
END='# <<< finder-tmdb'
INTERVAL=${TMDB_HOSTS_SYNC_SEC:-300}

# 兜底种子：list 读不到（finder 没起来 / 探测全挂 / 卷没挂上）时至少还能连。
# 值来自 2026-10-31 实测，会过期 —— 只是「有比没有好」，正常路径都走 list。
SEED='3.170.103.4	api.themoviedb.org
169.150.236.99	image.tmdb.org'

log() { echo "[tmdb-hosts] $*"; }

# 把 body（若干行 `IP<TAB>域名`）写进 /etc/hosts 的标记块。
# ★ /etc/hosts 是 Docker 从宿主机 bind mount 进来的**单文件**，
#   不能用 mv 覆盖（会 EBUSY），只能原地截断重写。
apply() {
    body=$1
    # ① 删掉上次写的块；② 删掉 extra_hosts 写下的 TMDB 行 —— 那些是旧 IP，
    #    而且排在文件前部，glibc 会优先返回它们，留着就等于没改。
    sed -e "/^# >>> finder-tmdb\$/,/^# <<< finder-tmdb\$/d" \
        -e "/[[:space:]]\(.*\.\)\?themoviedb\.org[[:space:]]*\$/d" \
        -e "/[[:space:]]\(.*\.\)\?tmdb\.org[[:space:]]*\$/d" \
        "$HOSTS" > /tmp/.hosts.base 2>/dev/null || cp "$HOSTS" /tmp/.hosts.base
    {
        cat /tmp/.hosts.base
        printf '%s\n' "$BEGIN"
        printf '%s\n' "$body"
        printf '%s\n' "$END"
    } > /tmp/.hosts.new
    cat /tmp/.hosts.new > "$HOSTS"
}

last=''
first=1
while :; do
    body=''
    if [ -r "$LIST" ]; then
        body=$(grep -E '^[0-9]' "$LIST" 2>/dev/null)
    fi
    if [ -z "$body" ]; then
        body=$SEED
        [ "$first" = 1 ] && log "没读到 $LIST，先用种子 IP 兜底"
    fi
    if [ "$first" = 1 ] || [ "$body" != "$last" ]; then
        if apply "$body"; then
            last=$body
            log "已同步 $(printf '%s\n' "$body" | grep -c .) 条：$(printf '%s\n' "$body" | awk '{printf "%s→%s ", $2, $1}')"
        else
            log "写入 /etc/hosts 失败（容器不是 root？）"
        fi
        first=0
    fi
    sleep "$INTERVAL"
done
