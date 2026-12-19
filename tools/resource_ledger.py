"""资源账本（Resource Ledger）：以「资源」为中心的持久化对账与状态管理模块。

将原本分散在 qBittorrent、磁盘、seedbank、organized.json 与 PT 站点的状态
收敛到 STATE_DIR/resources.db（SQLite WAL 模式），提供：
  1. 统一 6 状态机 compute_status(row)（彻底替代 A/B/C/D/G）
  2. 毫秒级读路径 list_resources() / get_resource() / status_counts()
  3. 任务运行态记录 check_runs（防重入 + 上次检查时间）
  4. 增量写入与局部更新 upsert_resource() / patch_resource() / delete_resource()
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

# 合法的主状态（downloading 与 complete 均不计入异常 issues）
STATUS_COMPLETE = "complete"
STATUS_DOWNLOADING = "downloading"
STATUS_CHECKING = "checking"
STATUS_MISSING_FILES = "missing_files"
STATUS_PARTIAL_DELETED = "partial_deleted"
STATUS_NO_TORRENT_USABLE = "no_torrent_usable"
STATUS_NO_TORRENT_BROKEN = "no_torrent_broken"
STATUS_RECORD_ONLY = "record_only"
STATUS_SEEDING_ERROR = "seeding_error"

# L3 取证的做种六态（与 tools/resource_sync.SEED_STATES 保持一致；
# 这里只用来统计分布，判定逻辑仍在 resource_sync._seed_evidence）
SEED_STATES = ("healthy", "idle", "no_report", "no_upload", "not_seeding", "unknown")

ALL_STATUSES = (
    STATUS_MISSING_FILES,
    STATUS_PARTIAL_DELETED,
    STATUS_SEEDING_ERROR,
    STATUS_NO_TORRENT_USABLE,
    STATUS_NO_TORRENT_BROKEN,
    STATUS_RECORD_ONLY,
    STATUS_DOWNLOADING,
    STATUS_CHECKING,
    STATUS_COMPLETE,
)

# qB 正在下载中的状态：此时 progress < 1.0 不应被判为「缺文件」
QB_DOWNLOADING_STATES = frozenset({
    "downloading",
    "forcedDL",
    "stalledDL",
    "queuedDL",
    "metaDL",
    "allocating",
    "checkingDL",
    "checkingResumeData",
})

# qB 过渡校验 / 移动 / 暂停未下完态：进度暂时 < 1.0 属正常，绝不判为「缺文件」异常
QB_TRANSITIONAL_STATES = frozenset({
    "checkingUP",
    "checkingDL",
    "checkingResumeData",
    "moving",
})
QB_PAUSED_DL_STATES = frozenset({"stoppedDL", "pausedDL"})

# qB 明确表示文件丢失的状态
QB_MISSING_STATES = frozenset({"missingFiles", "error"})

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS resources (
    resource_id        TEXT PRIMARY KEY,
    name               TEXT NOT NULL DEFAULT '',

    -- 1. 种子信息（允许为空）
    info_hash          TEXT DEFAULT '',
    torrent_path       TEXT DEFAULT '',
    magnet             TEXT DEFAULT '',
    site               TEXT DEFAULT 'unknown',
    torrent_id         TEXT DEFAULT '',

    -- 2. 位置与预期清单
    save_path          TEXT DEFAULT '',
    expected_files     TEXT DEFAULT '[]',
    total_size         INTEGER DEFAULT 0,

    -- 3. 磁盘实况（由 L2 扫盘更新）
    disk_exists        INTEGER DEFAULT 0,
    missing_files      TEXT DEFAULT '[]',
    disk_file_count    INTEGER DEFAULT 0,
    disk_status        TEXT DEFAULT 'unknown',
    last_disk_scan_at  INTEGER DEFAULT 0,
    copy_files         INTEGER DEFAULT -1,   -- 库内独立副本个数（-1 未核对）
    copy_bytes         INTEGER DEFAULT -1,   -- 这些副本占了多少字节
    copy_checked_at    INTEGER DEFAULT 0,    -- 上次副本核对时间

    -- 4. 客户端与 PT 做种实况（由 L1 / L3 更新）
    qb_exists          INTEGER DEFAULT 0,
    qb_state           TEXT DEFAULT '',
    qb_progress        REAL DEFAULT 0.0,
    qb_skipped         INTEGER DEFAULT 0,
    tracker_status     TEXT DEFAULT '',
    tracker_msg        TEXT DEFAULT '',
    pt_seeding_ok      INTEGER DEFAULT -1,
    pt_check_msg       TEXT DEFAULT '',
    last_qb_sync_at    INTEGER DEFAULT 0,
    last_pt_check_at   INTEGER DEFAULT 0,

    -- 4b. 做种健康度「三源取证」（第 A1 轮新增，见 docs/PROBE-MTEAM-SEEDING.md）
    -- 站方 API key 查不到「我的做种」，所以用客户端侧证据证明站方在统计：
    -- 本地状态 + 汇报活动(last_activity/tracker) + uploaded 增量 + tracker 报的种群。
    seed_state         TEXT DEFAULT '',
    seed_checked_at    INTEGER DEFAULT 0,
    seed_uploaded      INTEGER DEFAULT 0,
    seed_last_activity INTEGER DEFAULT 0,
    seed_num_complete  INTEGER DEFAULT -1,
    seed_num_incomplete INTEGER DEFAULT -1,
    seed_delta_bytes   INTEGER DEFAULT -1,
    seed_change_at     INTEGER DEFAULT 0,

    -- 5. 派生主状态与标记
    status             TEXT NOT NULL DEFAULT 'record_only',
    status_reason      TEXT DEFAULT '',
    is_local_only      INTEGER DEFAULT 0,
    ignored_until      INTEGER DEFAULT 0,
    -- 6. 文件级身份追踪与做种锚点（Mode A）
    display_name       TEXT DEFAULT '',
    vault_path         TEXT DEFAULT '',
    moved_count        INTEGER DEFAULT 0,
    deleted_count      INTEGER DEFAULT 0,
    ignored_file_count INTEGER DEFAULT 0,
    disk_sig           TEXT DEFAULT '',
    updated_at         INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_resources_status ON resources(status);
CREATE INDEX IF NOT EXISTS idx_resources_site   ON resources(site);
CREATE INDEX IF NOT EXISTS idx_resources_hash   ON resources(info_hash);

-- 文件级身份追踪表（Mode A：按 NTFS st_ino + media_ino + 懒计算 FastHash 识别移动/打散/主动删除）
CREATE TABLE IF NOT EXISTS resource_file_track (
    resource_id  TEXT NOT NULL,
    file_index   INTEGER NOT NULL DEFAULT -1,
    orig_rel     TEXT NOT NULL,
    size         INTEGER DEFAULT 0,
    st_dev       INTEGER DEFAULT 0,
    st_ino       INTEGER DEFAULT 0,
    media_ino    INTEGER DEFAULT 0,
    fast_hash    TEXT DEFAULT '',
    vault_path   TEXT DEFAULT '',
    media_path   TEXT DEFAULT '',
    state        TEXT NOT NULL DEFAULT 'ok',   -- ok | moved | deleted_media | missing | ignored | cross_disk | restoring
    trash_path   TEXT DEFAULT '',
    ignored      INTEGER DEFAULT 0,
    note         TEXT DEFAULT '',
    updated_at   INTEGER DEFAULT 0,
    PRIMARY KEY (resource_id, orig_rel)
);
CREATE INDEX IF NOT EXISTS idx_rft_rid ON resource_file_track(resource_id);
CREATE INDEX IF NOT EXISTS idx_rft_ino ON resource_file_track(st_dev, st_ino);

-- 入库文件明细（B32）：一条记录的「库内文件清单」。
-- 为什么单独一张表而不是往 resources 里塞 JSON：合集包一条记录就有几千个文件
-- （最大 3573），JSON 列每次读都要解全量，而删除/移动只关心「哪些文件归我」。
-- 这张表就是 organized.json 里 `files[].to / from / state` 的账本侧对应物 ——
-- 没有它，账本当唯一源头时会丢掉「删这条记录该删哪些库内文件」这个语义。
CREATE TABLE IF NOT EXISTS resource_files (
    resource_id TEXT NOT NULL,
    path        TEXT NOT NULL,          -- 库内落点（绝对路径，归一化后）
    src         TEXT DEFAULT '',        -- 下载区对应文件名（相对记录目录）
    state       TEXT DEFAULT '',        -- linked / copied / exists …
    updated_at  INTEGER DEFAULT 0,
    PRIMARY KEY (resource_id, path)
);
CREATE INDEX IF NOT EXISTS idx_resfiles_rid ON resource_files(resource_id);

CREATE TABLE IF NOT EXISTS check_runs (
    layer       TEXT PRIMARY KEY,
    running     INTEGER DEFAULT 0,
    started_at  INTEGER DEFAULT 0,
    finished_at INTEGER DEFAULT 0,
    duration_ms INTEGER DEFAULT 0,
    summary     TEXT DEFAULT '{}',
    last_error  TEXT DEFAULT ''
);

-- 差异校验的历史快照（迭代 B4 的观察期靠它，见 docs/PLAN-RESOURCE-V2.md）
-- 为什么不现算：B4 的前提是「差异连续两周为 0」，没有历史就永远判断不了。
CREATE TABLE IF NOT EXISTS diff_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            INTEGER NOT NULL,
    total         INTEGER DEFAULT 0,
    orphan        INTEGER DEFAULT 0,
    only_records  INTEGER DEFAULT 0,
    conflict      INTEGER DEFAULT 0,
    ledger_rows   INTEGER DEFAULT 0,
    record_rows   INTEGER DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_diff_runs_at ON diff_runs(at);
"""

_RESOURCE_COLUMNS = (
    "resource_id",
    "name",
    "info_hash",
    "torrent_path",
    "magnet",
    "site",
    "torrent_id",
    "save_path",
    "expected_files",
    "total_size",
    "disk_exists",
    "missing_files",
    "disk_file_count",
    "disk_status",
    "last_disk_scan_at",
    "copy_files",
    "copy_bytes",
    "copy_checked_at",
    "qb_exists",
    "qb_state",
    "qb_progress",
    "qb_skipped",
    "tracker_status",
    "tracker_msg",
    "pt_seeding_ok",
    "pt_check_msg",
    "last_qb_sync_at",
    "last_pt_check_at",
    "seed_state",
    "seed_checked_at",
    "seed_uploaded",
    "seed_last_activity",
    "seed_num_complete",
    "seed_num_incomplete",
    "seed_delta_bytes",
    "seed_change_at",
    "status",
    "status_reason",
    "is_local_only",
    "ignored_until",
    "display_name",
    "vault_path",
    "moved_count",
    "deleted_count",
    "ignored_file_count",
    "disk_sig",
    "updated_at",
)

_JSON_COLUMNS = frozenset({"expected_files", "missing_files"})


def normalize_path(path: str) -> str:
    """规范化路径用于无种子资源的唯一键与比对。"""
    if not path:
        return ""
    p = str(path).strip().replace("\\", "/")
    while "//" in p:
        p = p.replace("//", "/")
    if len(p) > 1 and p.endswith("/"):
        p = p.rstrip("/")
    return p


def make_resource_id(info_hash: str = "", save_path: str = "") -> str:
    """生成资源唯一主键：有 info_hash 用 40 位小写 hash，否则用 path:<规范路径>。"""
    h = str(info_hash or "").strip().lower()
    if h:
        return h
    norm = normalize_path(save_path)
    if not norm:
        raise ValueError("info_hash 和 save_path 不能同时为空")
    return f"path:{norm}"


def detect_site_from_trackers(trackers: List[Dict[str, Any]]) -> str:
    """根据 tracker URL 列表识别站点（mteam / public / unknown）。"""
    urls = []
    for tr in trackers or []:
        u = str(tr.get("url") or "").lower()
        if not u or u.startswith("**["):
            continue
        urls.append(u)
    for u in urls:
        if "m-team" in u or "mteam" in u:
            return "mteam"
    if urls:
        return "public"
    return "unknown"


# 一层检查超过这么久还没结束，就当它已经死了（进程被杀/重启留下的 running=1）
RUN_STALE_SEC = 1800


def compute_status(row: Dict[str, Any]) -> Tuple[str, str]:
    """纯函数：根据资源四维事实唯一推导 (status, status_reason)。

    判定优先级：
      1. 无种子信息：
         - disk_exists == 0 -> record_only（仅有记录）
         - disk_status in ('partial', 'corrupt', 'missing') -> no_torrent_broken（缺种子且文件异常）
         - is_local_only == 1 -> complete（完整 / 纯本地媒体）
         - 其余 -> no_torrent_usable（缺种子但文件可用）
      2. 有种子信息：
         - 磁盘明确缺失/残缺，或 qB 报错缺文件，或（qB 存在且非下载中且校验进度 < 1.0）-> missing_files（缺文件）
         - 非公开站且（qB 不存在 / tracker 异常 / PT 核对异常）-> seeding_error（做种异常）
         - 其余 -> complete（完整）
    """
    has_torrent = bool(
        str(row.get("info_hash") or "").strip()
        or str(row.get("torrent_path") or "").strip()
        or str(row.get("magnet") or "").strip()
    )
    disk_exists = int(row.get("disk_exists") or 0)
    disk_status = str(row.get("disk_status") or "unknown").strip().lower()
    missing_files = row.get("missing_files") or []
    if isinstance(missing_files, str):
        try:
            missing_files = json.loads(missing_files) or []
        except Exception:
            missing_files = []
    is_local_only = int(row.get("is_local_only") or 0)

    if not has_torrent:
        if not disk_exists:
            return STATUS_RECORD_ONLY, "仅有路径记录，磁盘上未找到文件"
        if disk_status in ("partial", "corrupt", "missing"):
            return STATUS_NO_TORRENT_BROKEN, "无种子记录且磁盘文件异常（%s）" % disk_status
        if is_local_only:
            return STATUS_COMPLETE, "已标记为纯本地媒体"
        return STATUS_NO_TORRENT_USABLE, "无种子记录，但磁盘文件完整可用"

    # 有种子信息
    qb_exists = int(row.get("qb_exists") or 0)
    qb_state = str(row.get("qb_state") or "").strip()
    qb_progress = float(row.get("qb_progress") or 0.0)
    qb_skipped = int(row.get("qb_skipped") or 0)
    site = str(row.get("site") or "unknown").strip().lower()
    tracker_status = str(row.get("tracker_status") or "").strip().lower()
    tracker_msg = str(row.get("tracker_msg") or "").strip()
    pt_seeding_ok = int(row.get("pt_seeding_ok") if row.get("pt_seeding_ok") is not None else -1)
    pt_check_msg = str(row.get("pt_check_msg") or "").strip()

    # 用户显式标记为纯本地媒体且不在 qB 中、磁盘文件完好 → 不再当作异常打扰
    if is_local_only and not qb_exists and disk_exists and disk_status not in ("missing", "partial", "corrupt"):
        return STATUS_COMPLETE, "已标记为纯本地媒体"

    # 正在校验 / 移动路径：独立归入 STATUS_CHECKING（既不进「需处理」也不混进「下载中」）
    # ★ 已迁入 .seed_vault 锚点的已完成种子，在批量迁入后会被 qB 排队等校验并临时标为 queuedDL（进度 0%），
    #   它们实际是在排队重校验而非重新下载，必须归入「校验中」而非「下载中」。
    _in_vault = bool(int(row.get("vault_migrated") or 0)) or "/.seed_vault/" in str(row.get("save_path") or "").replace("\\", "/")
    if qb_exists and (qb_state in QB_TRANSITIONAL_STATES or (qb_state == "queuedDL" and _in_vault)):
        pct = round(qb_progress * 100, 1)
        if qb_state == "moving":
            lbl = "正在移动路径"
        elif qb_state == "queuedDL":
            lbl = "排队等待校验"
        else:
            lbl = "正在校验文件"
        return STATUS_CHECKING, f"qB {lbl}（{pct:.1f}%），完成后自动恢复做种"

    if qb_exists and qb_state in QB_DOWNLOADING_STATES:
        pct = round(qb_progress * 100, 1)
        return STATUS_DOWNLOADING, "正在下载中（%.1f%%）" % pct

    if qb_exists and qb_state in QB_PAUSED_DL_STATES and qb_progress < 0.9999:
        pct = round(qb_progress * 100, 1)
        return STATUS_DOWNLOADING, "已暂停下载（%.1f%%）" % pct

    deleted_count = int(row.get("deleted_count") or 0)
    ignored_file_count = int(row.get("ignored_file_count") or 0)

    # Mode A 部分/主动删除判定：片库侧删了其中若干文件，其余继续做种，等待用户「补」或「忽略」
    if deleted_count > 0:
        return (
            STATUS_PARTIAL_DELETED,
            f"检测到 {deleted_count} 个文件在片库被主动删除（其余文件继续做种，可点「补」或「忽略」）",
        )

    # 缺文件判定：优先信任磁盘实况与 qB 校验后的真实进度（防稀疏文件误判）
    if disk_status in ("missing", "partial", "corrupt"):
        prefix = "" if qb_exists else "种子不在 qB 中，"
        suffix = f"（qB 中有 {qb_skipped} 个文件被设为跳过未下载）" if (qb_exists and qb_skipped > 0) else ""
        if missing_files:
            return STATUS_MISSING_FILES, f"{prefix}磁盘缺少 {len(missing_files)} 个文件{suffix}"
        return STATUS_MISSING_FILES, f"{prefix}磁盘文件不完整（{disk_status}）{suffix}"

    if qb_exists:
        if qb_state in QB_MISSING_STATES:
            return STATUS_MISSING_FILES, "qB 报告文件缺失（%s）" % qb_state
        if qb_state not in QB_DOWNLOADING_STATES and qb_progress < 0.9999 and ignored_file_count <= 0:
            pct = round(qb_progress * 100, 1)
            return STATUS_MISSING_FILES, "qB 校验进度未满（%.1f%%）" % pct

    # 做种异常判定（仅针对非 public 站点，或已明确 tracker 报错的 PT 种子）
    if site != "public":
        if not qb_exists:
            return STATUS_SEEDING_ERROR, "种子不在 qB 中，未做种"
        if tracker_status == "error":
            reason = f"Tracker 异常：{tracker_msg}" if tracker_msg else "Tracker 连接异常"
            return STATUS_SEEDING_ERROR, reason
        if pt_seeding_ok == 0:
            reason = f"PT 核对异常：{pt_check_msg}" if pt_check_msg else "PT 站未统计做种"
            return STATUS_SEEDING_ERROR, reason

    if site != "public" and pt_seeding_ok < 0:
        # 证据不足（首轮 / 排队但本轮无增长）：不判异常，也不谎称「均正常」。
        return STATUS_COMPLETE, "种子与文件正常；做种尚未证实（观察中，下一轮见分晓）"

    return STATUS_COMPLETE, "种子、文件与做种均正常"


def _encode_json(val: Any, default: str = "[]") -> str:
    if val is None:
        return default
    if isinstance(val, str):
        return val
    return json.dumps(val, ensure_ascii=False)


def _decode_json(val: Any, default: Any) -> Any:
    if val is None:
        return default
    if not isinstance(val, str):
        return val
    try:
        return json.loads(val)
    except Exception:
        return default


# 老库升级：CREATE TABLE IF NOT EXISTS 不会给已存在的表补列，所以这里逐个 ALTER。
# 幂等：列已存在时 sqlite 抛 OperationalError，忽略即可。
_MIGRATE_COLUMNS = (
    ("seed_state", "TEXT DEFAULT ''"),
    ("seed_checked_at", "INTEGER DEFAULT 0"),
    ("seed_uploaded", "INTEGER DEFAULT 0"),
    ("seed_last_activity", "INTEGER DEFAULT 0"),
    ("seed_num_complete", "INTEGER DEFAULT -1"),
    ("seed_num_incomplete", "INTEGER DEFAULT -1"),
    ("seed_delta_bytes", "INTEGER DEFAULT -1"),
    ("seed_change_at", "INTEGER DEFAULT 0"),
    ("copy_files", "INTEGER DEFAULT -1"),
    ("copy_bytes", "INTEGER DEFAULT -1"),
    ("copy_checked_at", "INTEGER DEFAULT 0"),
    ("qb_skipped", "INTEGER DEFAULT 0"),
    ("display_name", "TEXT DEFAULT ''"),
    ("vault_path", "TEXT DEFAULT ''"),
    ("moved_count", "INTEGER DEFAULT 0"),
    ("deleted_count", "INTEGER DEFAULT 0"),
    ("ignored_file_count", "INTEGER DEFAULT 0"),
    ("disk_sig", "TEXT DEFAULT ''"),
)


def _migrate_columns(conn) -> None:
    """给已存在的老库补新列（幂等）。"""
    have = {r[1] for r in conn.execute("PRAGMA table_info(resources)").fetchall()}
    for col, decl in _MIGRATE_COLUMNS:
        if col in have:
            continue
        conn.execute(f"ALTER TABLE resources ADD COLUMN {col} {decl}")
    have_rft = {r[1] for r in conn.execute("PRAGMA table_info(resource_file_track)").fetchall()}
    if have_rft and "media_ino" not in have_rft:
        conn.execute("ALTER TABLE resource_file_track ADD COLUMN media_ino INTEGER DEFAULT 0")


def deep_compare(row: Dict[str, Any], rec: Dict[str, Any],
                 ledger_files: Any = None) -> Dict[str, Any]:
    """一对「账本行 vs 入库记录」的逐项比对（纯函数，不碰磁盘）。

    为什么要它：`ledger_diff` 只比「有没有 / 落点对不对」，回答的是**现在一致吗**。
    而「账本能不能取代 organized.json 当唯一源头」（B4）要回答的是另一件事：
    **账本记的东西够不够**。organized.json 里每条记录还带着 kind / category /
    dest / files[].to / files[].state / added_files / meta —— 账本里有没有对应物，
    决定了换源头会不会丢掉这些语义。

    这里只做「能对上的就比、对不上的单独列出来」，不判断对错：
      files_same     文件条数一致（账本 expected_files vs 记录 files）
      name_same      名字一致（账本 name vs 记录 src，qB 的种名常带扩展名/目录名，
                     不一致很正常，只做参考）
      ledger_only    只有账本有的字段（相对这条记录而言）
      record_only    只有记录有的字段（= 换源头会丢的语义）
    """
    row = row if isinstance(row, dict) else {}
    rec = rec if isinstance(rec, dict) else {}
    ef = row.get("expected_files")
    if isinstance(ef, str):
        try:
            ef = json.loads(ef or "[]")
        except (TypeError, ValueError):
            ef = []
    if not isinstance(ef, list):
        ef = []
    rfiles = rec.get("files") if isinstance(rec.get("files"), list) else []
    # B32：账本侧的文件明细条数（`resource_files` 表）。传了就以它为准 ——
    # `expected_files` 是「qB 说这个种子有哪些文件」，明细才是「这条记录管哪些库内文件」。
    if ledger_files is None:
        ledger_n = len(ef)
        files_source = "expected_files"
    else:
        try:
            ledger_n = int(ledger_files)
        except (TypeError, ValueError):
            ledger_n = 0
        files_source = "resource_files"
    name = str(row.get("name") or "").strip()
    src = str(rec.get("src") or "").strip()
    # ★ 比「去重后的库内落点数」，不是 `len(files)`：organized.json 的 files[] 是
    #   「每个源文件一条」，多个源文件落到同一个库内路径是真实存在的
    #   （2026-11-27 实测：镖人那条 .md5 目标出现 9 次、预览 gif 出现 4 次）。
    #   拿原始条数比会得出「账本缺文件」的假结论。
    _rec_paths = set()
    for f in rfiles:
        if not isinstance(f, dict):
            continue
        t = str(f.get("to") or f.get("path") or "").strip()
        if t:
            _rec_paths.add(normalize_path(t))
    files_record_uniq = len(_rec_paths) or len(rfiles)
    files_same = ledger_n == files_record_uniq
    return {
        "files_ledger": ledger_n,
        "files_record": len(rfiles),
        "files_record_uniq": files_record_uniq,
        "files_source": files_source,
        "files_same": files_same,
        "name_ledger": name,
        "name_record": src,
        # 名字只比「最后一段」：账本 name 常是下载路径（/data/downloads/tv/xxx），
        # 记录 src 常是种子的裸名字（xxx），拿全路径比永远不等，那是假差异。
        "name_same": bool(name) and bool(src) and (
            os.path.basename(name.rstrip("/")) == os.path.basename(src.rstrip("/"))),
        "record_only": sorted(k for k in rec.keys()
                              if k not in ("info_hash", "hash", "name", "src")),
        "ledger_only": sorted(k for k in row.keys()
                              if k in ("expected_files", "total_size", "disk_status",
                                       "qb_progress", "seed_state", "pt_seeding_ok",
                                       "copy_files")),
    }


def _diff_count(val: Any) -> int:
    """将差异快照字段统一折算为非负整数（兼容数字或列表/集合）。"""
    if isinstance(val, (list, tuple, set, dict)):
        return len(val)
    try:
        return max(0, int(val or 0))
    except (TypeError, ValueError):
        return 0


class ResourceLedger:
    """线程安全的 SQLite 资源账本。"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._lock = threading.RLock()
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        # ★ 日志模式：默认 DELETE，不用 WAL。
        #   这台机器的 STATE_DIR 在 Docker Desktop 的 9P 挂载上，而 WAL 依赖共享内存
        #   映射 + 精确文件锁，9P 两者都不保证。2026-11-26 就因此把库写成了
        #   `database disk image is malformed`（同一天 H: 盘还有介质级 CRC 错）。
        #   DELETE 模式的代价只是每次提交多一次 rename —— 这个库本来就慢在提交上。
        #   想换回 WAL：LEDGER_JOURNAL=WAL（例如把 STATE_DIR 挪到本地盘之后）。
        mode = (os.environ.get("LEDGER_JOURNAL") or "DELETE").strip().upper()
        if mode not in ("DELETE", "TRUNCATE", "PERSIST", "WAL", "MEMORY", "OFF"):
            mode = "DELETE"
        try:
            conn.execute("PRAGMA journal_mode=%s;" % mode)
        except sqlite3.DatabaseError:
            try:
                conn.execute("PRAGMA journal_mode=DELETE;")
            except sqlite3.DatabaseError:
                pass
        conn.execute("PRAGMA synchronous=%s;"
                     % (os.environ.get("LEDGER_SYNC") or "NORMAL").strip().upper())
        return conn

    def quarantined_path(self):
        """本次启动如果隔离过坏库，这里是那个文件名；否则空串。"""
        return getattr(self, "_quarantined", "")

    @staticmethod
    def _check_corrupt(path: str) -> str:
        """体检一个库文件：能读且 quick_check 通过就返回空串，否则返回原因。"""
        if not os.path.exists(path):
            return ""
        try:
            conn = sqlite3.connect(path, timeout=5.0)
            try:
                row = conn.execute("PRAGMA quick_check").fetchone()
                if not row or str(row[0]).lower() != "ok":
                    return "quick_check 未通过（%s）" % (str(row[0])[:80] if row else "无返回")
                return ""
            finally:
                conn.close()
        except sqlite3.DatabaseError as exc:
            return "%s: %s" % (type(exc).__name__, exc)

    def _quarantine(self, why: str) -> str:
        """把坏库挪到 `*.corrupt-<时间戳>`，成功返回新名字，失败返回空串。

        Windows 上刚被 sqlite 打开过的文件偶尔还占着句柄，改名会 ERROR_SHARING_VIOLATION，
        所以重试三次；三次都不行就说明这个路径动不了，交给调用方换一条路走。
        """
        stamp = time.strftime("%Y%m%d-%H%M%S")
        target = "%s.corrupt-%s" % (self.db_path, stamp)
        moved = []
        for _attempt in range(3):
            moved = []
            failed = False
            for suf in ("", "-wal", "-shm"):
                src = self.db_path + suf
                if not os.path.exists(src):
                    continue
                try:
                    os.replace(src, target + suf)
                    moved.append(target + suf)
                except OSError as exc:
                    failed = True
                    last = exc
                    break
            if not failed:
                break
            time.sleep(0.25)
        if not moved:
            print("[ledger] 账本库损坏（%s），但文件挪不动（%s）"
                  % (why, type(last).__name__ if 'last' in dir() else "未知"), flush=True)
            return ""
        print("[ledger] 账本库损坏（%s），已隔离为 %s，将重建空库"
              % (why, ", ".join(moved)), flush=True)
        self._quarantined = target
        return target

    def _quarantine_if_corrupt(self) -> str:
        """打开前体检；坏库隔离掉、必要时改用它旁边的 `*.recovered` 继续跑。

        为什么要有这一步：9P 上写坏过的 SQLite 文件会让 `sqlite3.connect` 之后的
        第一条语句抛 `DatabaseError`，而账本是在请求线程里懒加载的 —— 一处抛错会把
        「同步 qB」「核对磁盘」「资源列表」全带崩，用户看到的是一整片 500。
        退一步：坏库改名留档，新建空库，L1 同步一跑就能重建回来；改名也失败（句柄占着）
        就换 `resources.db.recovered` 这条路径接着跑，坏库原样留着给排障。
        """
        why = self._check_corrupt(self.db_path)
        if not why:
            return ""
        if self._quarantine(why):
            return self._quarantined
        alt = self.db_path + ".recovered"
        print("[ledger] 改用备用库文件 %s（坏库原样留着）" % alt, flush=True)
        self._quarantined = alt
        self.db_path = alt
        return alt

    def _init_db(self) -> None:
        with self._lock:
            self._quarantine_if_corrupt()
            conn = self._connect()
            try:
                conn.executescript(_SCHEMA_SQL)
                _migrate_columns(conn)
                for layer in ("qb", "disk", "pt"):
                    conn.execute(
                        "INSERT OR IGNORE INTO check_runs (layer) VALUES (?)",
                        (layer,),
                    )
                conn.commit()
            finally:
                conn.close()

    def _row_to_dict(self, row: sqlite3.Row) -> Dict[str, Any]:
        d = dict(row)
        d["expected_files"] = _decode_json(d.get("expected_files"), [])
        d["missing_files"] = _decode_json(d.get("missing_files"), [])
        # 「忽略中」对前端有用：界面要给它打标记、把「忽略 30 天」换成「取消忽略」。
        d["ignored"] = bool(int(d.get("ignored_until") or 0) > int(time.time()))
        return d

    def get_resource(self, resource_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT * FROM resources WHERE resource_id = ?",
                    (resource_id,),
                )
                row = cur.fetchone()
                return self._row_to_dict(row) if row else None
            finally:
                conn.close()

    def upsert_resource(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """插入或合并更新单条资源，自动重算 status 与 status_reason。"""
        with self._lock:
            conn = self._connect()
            try:
                out = self._upsert_conn(conn, data)
                conn.commit()
                return out
            finally:
                conn.close()

    def upsert_many(self, rows: List[Dict[str, Any]]) -> int:
        """批量 upsert：一个连接、一次提交。

        为什么需要它（迭代 B3）：账本库在 9P 挂载上，**每次 commit 都要 25–45ms**
        （实测 34 条 upsert 花了 1.5s，其中 commit+close 占 2.5s 的累计）。
        同步 qB 一次要写几十条，逐条提交就是几十次 fsync —— 全花在等磁盘上。
        这里把整批放进一个事务，语义与逐条 upsert 完全一致。
        """
        if not rows:
            return 0
        n = 0
        with self._lock:
            conn = self._connect()
            try:
                for data in rows:
                    if isinstance(data, dict):
                        self._upsert_conn(conn, data)
                        n += 1
                conn.commit()
            finally:
                conn.close()
        return n

    def _upsert_conn(self, conn: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        """合并 + 重算状态 + 写一行（**不提交**，事务由调用方管）。"""
        rid = str(data.get("resource_id") or "").strip()
        if not rid:
            rid = make_resource_id(data.get("info_hash", ""), data.get("save_path", ""))
        cur = conn.execute(
            "SELECT * FROM resources WHERE resource_id = ?", (rid,)
        )
        existing = cur.fetchone()
        merged: Dict[str, Any] = self._row_to_dict(existing) if existing else {
            "resource_id": rid,
            "name": "",
            "info_hash": "",
            "torrent_path": "",
            "magnet": "",
            "site": "unknown",
            "torrent_id": "",
            "save_path": "",
            "expected_files": [],
            "total_size": 0,
            "disk_exists": 0,
            "missing_files": [],
            "disk_file_count": 0,
            "disk_status": "unknown",
            "last_disk_scan_at": 0,
            "copy_files": -1,
            "copy_bytes": -1,
            "copy_checked_at": 0,
            "qb_exists": 0,
            "qb_state": "",
            "qb_progress": 0.0,
            "qb_skipped": 0,
            "tracker_status": "",
            "tracker_msg": "",
            "pt_seeding_ok": -1,
            "pt_check_msg": "",
            "last_qb_sync_at": 0,
            "last_pt_check_at": 0,
            "is_local_only": 0,
            "ignored_until": 0,
            "display_name": "",
            "vault_path": "",
            "moved_count": 0,
            "deleted_count": 0,
            "ignored_file_count": 0,
            "disk_sig": "",
        }
        for k, v in data.items():
            if k in _RESOURCE_COLUMNS and k not in ("status", "status_reason", "updated_at"):
                merged[k] = v
        merged["resource_id"] = rid
        if merged.get("info_hash"):
            merged["info_hash"] = str(merged["info_hash"]).strip().lower()
        if merged.get("save_path"):
            merged["save_path"] = normalize_path(merged["save_path"])

        status, reason = compute_status(merged)
        merged["status"] = status
        merged["status_reason"] = reason
        # ★ 2026-11-26（第 13 轮）：忽略只是「暂时别烦我」，不是永久状态。
        #   等它**刚好转**成 complete 时把忽略清掉 —— 否则这条记录会带着
        #   30 天的忽略期一直藏在列表外面，用户根本看不到它已经修好。
        #   注意只在「从别的状态变成 complete」时清：本来就 complete 的行
        #   再点「忽略」是用户的明确意愿，不能当场给他撤销。
        _prev_status = (existing["status"] if existing else "")
        if (status == STATUS_COMPLETE and _prev_status and _prev_status != STATUS_COMPLETE
                and int(merged.get("ignored_until") or 0)):
            merged["ignored_until"] = 0
        merged["updated_at"] = int(time.time())

        values = []
        for col in _RESOURCE_COLUMNS:
            val = merged.get(col)
            if col in _JSON_COLUMNS:
                val = _encode_json(val, "[]")
            values.append(val)

        placeholders = ",".join("?" for _ in _RESOURCE_COLUMNS)
        cols_sql = ",".join(_RESOURCE_COLUMNS)
        conn.execute(
            f"INSERT OR REPLACE INTO resources ({cols_sql}) VALUES ({placeholders})",
            values,
        )
        return merged

    def patch_resource(self, resource_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """局部更新已存在的资源并重算状态；不存在时返回 None。"""
        with self._lock:
            cur = self.get_resource(resource_id)
            if not cur:
                return None
            cur.update(patch)
            cur["resource_id"] = resource_id
            return self.upsert_resource(cur)

    def delete_resource(self, resource_id: str) -> bool:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "DELETE FROM resources WHERE resource_id = ?",
                    (resource_id,),
                )
                # 明细与 Mode A 追踪一起清：留着会变成孤儿行，重下同 hash 种子会误继承旧状态
                conn.execute("DELETE FROM resource_files WHERE resource_id = ?",
                             (resource_id,))
                conn.execute("DELETE FROM resource_file_track WHERE resource_id = ?",
                             (resource_id,))
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def set_files(self, resource_id: str, files: Iterable[Any], src: str = "") -> int:
        """替换一条记录的「库内文件明细」（整体替换，幂等）。

        `files` 可以是 organized.json 的 `files[]`（`{from,to,state}`），
        也可以是纯路径列表。返回写进去的行数。空列表 = 清空（记录已经没文件了）。
        """
        if not resource_id:
            return 0
        rows: List[Tuple[str, str, str]] = []
        seen = set()
        for f in (files or []):
            if isinstance(f, dict):
                to = str(f.get("to") or f.get("path") or "").strip()
                fr = str(f.get("from") or "").strip()
                st = str(f.get("state") or "").strip()
            else:
                to, fr, st = str(f or "").strip(), "", ""
            if not to:
                continue
            p = normalize_path(to)
            if not p or p in seen:
                continue
            seen.add(p)
            rows.append((p, fr, st))
        now = int(time.time())
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM resource_files WHERE resource_id = ?",
                             (resource_id,))
                if rows:
                    conn.executemany(
                        "INSERT OR REPLACE INTO resource_files "
                        "(resource_id, path, src, state, updated_at) VALUES (?, ?, ?, ?, ?)",
                        [(resource_id, p, fr, st, now) for (p, fr, st) in rows],
                    )
                conn.commit()
                return len(rows)
            finally:
                conn.close()

    def files_of(self, resource_id: str, limit: int = 0) -> List[Dict[str, Any]]:
        """一条记录的库内文件明细（按落点排序）。"""
        if not resource_id:
            return []
        sql = ("SELECT path, src, state, updated_at FROM resource_files "
               "WHERE resource_id = ? ORDER BY path")
        args: List[Any] = [resource_id]
        if limit and int(limit) > 0:
            sql += " LIMIT ?"
            args.append(int(limit))
        with self._lock:
            conn = self._connect()
            try:
                return [dict(r) for r in conn.execute(sql, args).fetchall()]
            finally:
                conn.close()

    def file_counts(self) -> Dict[str, int]:
        """`{resource_id: 明细条数}`，深层比对一次查全，别逐条查。"""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT resource_id, COUNT(*) AS n FROM resource_files "
                    "GROUP BY resource_id")
                return {r["resource_id"]: int(r["n"]) for r in cur.fetchall()}
            finally:
                conn.close()

    def clear_files(self, resource_id: str) -> int:
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("DELETE FROM resource_files WHERE resource_id = ?",
                                   (resource_id,))
                conn.commit()
                return cur.rowcount or 0
            finally:
                conn.close()

    def record_diff(self, diff: Dict[str, Any], min_gap: int = 3600) -> int:
        """记一次差异快照；`min_gap` 秒内已经记过就跳过（默认每小时最多一条）。

        为什么限流：`GET /api/ledger/diff` 前端每次打开资源账本都会调，
        一天几百次也没意义 —— 观察期只需要「每天至少一条」。
        """
        if not isinstance(diff, dict):
            return 0
        # ★ 没有入库记录可比就不记。2026-11-26 踩过：单独起的进程里
        #   `organizer` 还没 `_load_state()`（懒加载），`_org_items()` 是空的 →
        #   41 条账本全被判「只在账本里」，观察期第一天就被记成「脏」。
        #   （同族问题见台账 B17：`structural_roots()` 也是没先加载就为空。）
        if _diff_count(diff.get("record_rows")) <= 0:
            return 0
        now = int(time.time())
        with self._lock:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT at FROM diff_runs ORDER BY at DESC LIMIT 1"
                ).fetchone()
                if row and now - int(row["at"] or 0) < int(min_gap):
                    return 0
                conn.execute(
                    "INSERT INTO diff_runs (at, total, orphan, only_records, conflict,"
                    " ledger_rows, record_rows) VALUES (?,?,?,?,?,?,?)",
                    (now,
                     _diff_count(diff.get("count")),
                     _diff_count(diff.get("orphan_count")),
                     _diff_count(diff.get("only_records")),
                     _diff_count(diff.get("conflict")),
                     _diff_count(diff.get("ledger_rows")),
                     _diff_count(diff.get("record_rows"))),
                )
                conn.commit()
                return 1
            finally:
                conn.close()

    def diff_history(self, days: int = 30) -> List[Dict[str, Any]]:
        """最近 `days` 天的差异快照，按时间倒序。"""
        since = int(time.time()) - max(1, int(days)) * 86400
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT * FROM diff_runs WHERE at >= ? ORDER BY at DESC",
                    (since,),
                ).fetchall()
                return [dict(r) for r in rows]
            finally:
                conn.close()

    def delete_by_path(self, path: str) -> int:
        """按落点路径删行（含它下面的子路径）。

        为什么需要它：账本里有两类行——有 info_hash 的（键 = hash）和只有路径的
        本地资源（键 = 路径哈希）。删掉一条入库记录时，只按 hash 删会留下后者，
        界面上就出现「文件都没了，账本还写着仅有记录」。
        """
        p = normalize_path(path)
        if not p:
            return 0
        with self._lock:
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT resource_id FROM resources WHERE save_path = ? OR save_path LIKE ?",
                    (p, p.rstrip("/") + "/%"),
                ).fetchall()
                rids = [r[0] for r in rows]
                if not rids:
                    return 0
                ph = ",".join("?" for _ in rids)
                conn.execute(f"DELETE FROM resource_files WHERE resource_id IN ({ph})", rids)
                conn.execute(f"DELETE FROM resource_file_track WHERE resource_id IN ({ph})", rids)
                cur = conn.execute(f"DELETE FROM resources WHERE resource_id IN ({ph})", rids)
                conn.commit()
                return cur.rowcount or 0
            finally:
                conn.close()

    def all_rows(self) -> List[Dict[str, Any]]:
        """全部资源行（含忽略），给差异校验用。"""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute("SELECT * FROM resources")
                return [self._row_to_dict(r) for r in cur.fetchall()]
            finally:
                conn.close()

    def ledger_diff(self, entries: Dict[str, Any],
                    deep: bool = False) -> Dict[str, Any]:
        """账本 vs 入库记录（organized.json）的**只读**差异报告。

        `entries` 是 `{绝对下载路径或条目名: 记录}`（organizer._org_items() 的产物）。
        返回四类差异，一条都不自动修 —— 这份报告只用来让人看见不一致：

          only_ledger  账本里有、入库记录里找不到（删了没清账 / 记录被手工改过）
          only_records 入库记录里有、账本里没有（入了库没进账 / 账本被清过）
          conflict     两边都有，但落点/名字对不上
          count        三类之和

        比对键优先用 info_hash，没有 hash 的（纯本地资源）用规范化路径。
        这是「账本能不能升级成唯一源头」的判断依据：连续为 0 才谈得上。

        `deep=True` 时额外给一段 `deep`：对每一对能对上的行做逐项比对
        （文件条数、名字、以及**记录里有而账本没有的字段**）。那是 B4 决策要的
        另一份证据 —— 差异为 0 只说明「现在一致」，不说明「账本记得够」。
        """
        recs = entries if isinstance(entries, dict) else {}
        by_hash: Dict[str, str] = {}
        by_path: Dict[str, str] = {}
        for key, rec in recs.items():
            if not isinstance(rec, dict):
                continue
            h = str(rec.get("info_hash") or rec.get("hash") or "").strip().lower()
            if h:
                by_hash[h] = key
            src = str(rec.get("src") or "").strip()
            p = normalize_path(src if src.startswith("/") else str(key))
            if p.startswith("/"):
                by_path[p] = key

        only_ledger: List[Dict[str, Any]] = []
        conflict: List[Dict[str, Any]] = []
        matched_hash = set()
        matched_path = set()
        for row in self.all_rows():
            h = str(row.get("info_hash") or "").strip().lower()
            p = normalize_path(str(row.get("save_path") or ""))
            key = (by_hash.get(h) if h else "") or (by_path.get(p) if p else "")
            if not key:
                # qB 里还活着的种子本来就可能没有入库记录（刚下完还没整理、
                # 刷流临时种）—— 那是正常状态，不算「幽灵」。真正值得看的是
                # 「既没有记录、qB 里也没有」的行：那是删了没清账的残留。
                _qb = int(row.get("qb_exists") or 0)
                _disk = int(row.get("disk_exists") or 0)
                # 「缺种子但文件还在」是**合法资源**（六状态里就有这一态），不是幽灵：
                # 事故后这种情况会成批出现（种子没了、文件从坏盘救回来了）。
                # 真正的幽灵是「没有记录、qB 里没有、盘上也没有」—— 那才是删了没清账。
                only_ledger.append({
                    "resource_id": row.get("resource_id"),
                    "name": row.get("name"),
                    "save_path": row.get("save_path"),
                    "status": row.get("status"),
                    "qb_exists": _qb,
                    "disk_exists": _disk,
                    "orphan": (not _qb) and (not _disk),
                    "no_torrent": (not _qb) and bool(_disk),
                })
                continue
            if h:
                matched_hash.add(h)
            if p:
                matched_path.add(p)
            rec = recs.get(key) or {}
            rec_src = str(rec.get("src") or "").strip()
            rec_path = normalize_path(rec_src if rec_src.startswith("/") else str(key))
            # 单文件种子：qB 的 content_path 是**文件**路径，而入库记录的 src 是
            # 它所在的目录 —— 两者是「同一条资源」的两种说法，不能报冲突。
            # 实盘第一次跑就差出 3 条这种假冲突（海贼王单集 / Dont.Look.Up）。
            _same = bool(p) and bool(rec_path) and (
                p == rec_path
                or p.startswith(rec_path.rstrip("/") + "/")
                or rec_path.startswith(p.rstrip("/") + "/"))
            if p and rec_path.startswith("/") and not _same:
                conflict.append({
                    "why": "落点不一致",
                    "resource_id": row.get("resource_id"),
                    "name": row.get("name") or rec.get("name"),
                    "ledger_path": p,
                    "record_path": rec_path,
                })
            elif (row.get("name") or "") and rec.get("name") and \
                    str(row.get("name")) != str(rec.get("name")):
                conflict.append({
                    "why": "名字不一致",
                    "resource_id": row.get("resource_id"),
                    "ledger_name": row.get("name"),
                    "record_name": rec.get("name"),
                })

        only_records: List[Dict[str, Any]] = []
        said = set()          # 同一条记录别既按 hash 报一次、又按路径报一次
        for h, key in by_hash.items():
            if h in matched_hash or key in said:
                continue
            said.add(key)
            rec = recs.get(key) or {}
            only_records.append({"hash": h, "key": key,
                                 "name": rec.get("name"),
                                 "save_path": normalize_path(str(rec.get("src") or ""))})
        for p, key in by_path.items():
            if p in matched_path or key in said:
                continue
            rec = recs.get(key) or {}
            h = str(rec.get("info_hash") or rec.get("hash") or "").strip().lower()
            if h and h in matched_hash:
                continue
            said.add(key)
            only_records.append({"hash": h, "key": key,
                                 "name": rec.get("name"), "save_path": p})

        orphan = [x for x in only_ledger if x.get("orphan")]
        no_torrent = [x for x in only_ledger if x.get("no_torrent")]
        # 「真脏」= 真幽灵 + 落点/名字冲突 + 只在记录里。qB 里还活着的「只在账本里」
        # （刷流临时种、刚下完还没整理）不算脏 —— 界面上把这两个数分开显示，
        # 否则用户看到一个永远清不到 0 的数字会以为坏了。
        dirty = len(orphan) + len(conflict) + len(only_records)
        deep_out = None
        if deep:
            deep_out = {
                "pairs": 0,
                "files_same": 0,
                "files_diff": 0,
                "name_same": 0,
                "name_diff": 0,
                "record_only": [],
                "files_diff_samples": [],
                "name_diff_samples": [],
            }
            seen_fields = set()
            counts = self.file_counts()          # B32：一次查全，别逐条查
            deep_out["files_source"] = ("resource_files"
                                        if counts else "expected_files")
            for row in self.all_rows():
                h = str(row.get("info_hash") or "").strip().lower()
                p = normalize_path(str(row.get("save_path") or ""))
                key = (by_hash.get(h) if h else "") or (by_path.get(p) if p else "")
                if not key:
                    continue
                d = deep_compare(row, recs.get(key) or {},
                                 ledger_files=counts.get(row.get("resource_id")))
                deep_out["pairs"] += 1
                if d["files_same"]:
                    deep_out["files_same"] += 1
                else:
                    deep_out["files_diff"] += 1
                    if len(deep_out["files_diff_samples"]) < 20:
                        deep_out["files_diff_samples"].append({
                            "name": d["name_ledger"] or d["name_record"],
                            "ledger": d["files_ledger"],
                            "record": d.get("files_record_uniq", d["files_record"]),
                            "record_raw": d["files_record"],
                            "source": d.get("files_source")})
                if d["name_same"]:
                    deep_out["name_same"] += 1
                else:
                    deep_out["name_diff"] += 1
                    if len(deep_out["name_diff_samples"]) < 20:
                        deep_out["name_diff_samples"].append({
                            "ledger": d["name_ledger"][:60], "record": d["name_record"][:60]})
                seen_fields.update(d["record_only"])
            deep_out["record_only"] = sorted(seen_fields)
        return {
            "ok": True,
            "dirty_count": dirty,
            "no_torrent_count": len(no_torrent),
            "only_ledger_no_torrent": no_torrent[:200],
            "count": len(only_ledger) + len(only_records) + len(conflict),
            "orphan_count": len(orphan),
            "only_ledger_orphan": orphan[:200],
            "only_ledger": only_ledger[:200],
            "only_records": only_records[:200],
            "conflict": conflict[:200],
            "ledger_rows": len(self.all_rows()),
            "record_rows": len([1 for v in recs.values() if isinstance(v, dict)]),
            "deep": deep_out,
        }

    def list_resources(
        self,
        status: str = "all",
        site: str = "all",
        q: str = "",
        include_ignored: bool = False,
        seed_state: str = "",
    ) -> Dict[str, Any]:
        """查询资源列表与 6 状态计数，供 GET /api/resources 毫秒级返回。

        `seed_state` 是 L3 取证结果的二次筛选（healthy/idle/no_report/no_upload/
        not_seeding/unknown），只影响列表，不影响状态计数。
        """
        now = int(time.time())
        with self._lock:
            conn = self._connect()
            try:
                # 1. 计算各状态数量。**计数一律按「未忽略」统计**：忽略只是把条目从
                #    列表里藏起来，不该改变标签上的数字（否则一点「已忽略」，
                #    每个标签的数字全变，用户会以为数据出错了）。忽略中的条数单独给。
                counts = {s: 0 for s in ALL_STATUSES}
                cur = conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM resources "
                    "WHERE (ignored_until = 0 OR ignored_until < ?) GROUP BY status",
                    (now,),
                )
                for r in cur.fetchall():
                    st = r["status"]
                    if st in counts:
                        counts[st] = int(r["cnt"])
                counts["issues"] = sum(
                    counts[s] for s in ALL_STATUSES
                    if s not in (STATUS_COMPLETE, STATUS_DOWNLOADING, STATUS_CHECKING)
                )
                counts["all"] = sum(counts[s] for s in ALL_STATUSES)
                cur = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM resources "
                    "WHERE copy_files > 0 AND (ignored_until = 0 OR ignored_until < ?)",
                    (now,),
                )
                counts["copies"] = int((cur.fetchone() or {"cnt": 0})["cnt"])
                cur = conn.execute(
                    "SELECT COUNT(*) AS cnt FROM resources WHERE ignored_until > ?",
                    (now,),
                )
                counts["ignored"] = int((cur.fetchone() or {"cnt": 0})["cnt"])

                # L3 取证的做种分布（只统计未忽略的，口径与上面一致）
                seed_counts = {k: 0 for k in SEED_STATES}
                cur = conn.execute(
                    "SELECT seed_state, COUNT(*) AS cnt FROM resources "
                    "WHERE seed_state != '' AND (ignored_until = 0 OR ignored_until < ?) "
                    "GROUP BY seed_state",
                    (now,),
                )
                for r in cur.fetchall():
                    ss = str(r["seed_state"] or "")
                    if ss in seed_counts:
                        seed_counts[ss] = int(r["cnt"])

                # 2. 按筛选条件查列表（status='ignored' 就是「只看忽略中的」）
                where: List[str] = []
                params: List[Any] = []
                if status == "ignored":
                    where.append("ignored_until > ?")
                    params.append(now)
                else:
                    if not include_ignored:
                        where.append("(ignored_until = 0 OR ignored_until < ?)")
                        params.append(now)
                    if status == "issues":
                        where.append("status NOT IN (?, ?, ?)")
                        params.extend([STATUS_COMPLETE, STATUS_DOWNLOADING, STATUS_CHECKING])
                    elif status == "copies":
                        where.append("copy_files > 0")
                    elif status and status != "all":
                        where.append("status = ?")
                        params.append(status)
                if site and site != "all":
                    where.append("site = ?")
                    params.append(site)
                if seed_state and seed_state != "all":
                    where.append("seed_state = ?")
                    params.append(seed_state)
                if q:
                    where.append("(name LIKE ? OR display_name LIKE ? OR save_path LIKE ? OR info_hash LIKE ?)")
                    like = f"%{q}%"
                    params.extend([like, like, like, like])

                where_sql = ("WHERE " + " AND ".join(where)) if where else ""
                cur = conn.execute(
                    f"SELECT * FROM resources {where_sql} ORDER BY updated_at DESC, name ASC",
                    params,
                )
                items = [self._row_to_dict(r) for r in cur.fetchall()]
                runs = self.get_check_runs(conn)
                return {
                    "ok": True,
                    "items": items,
                    "counts": counts,
                    "seed_counts": seed_counts,
                    "check_runs": runs,
                }
            finally:
                conn.close()

    def get_check_runs(self, conn: Optional[sqlite3.Connection] = None) -> Dict[str, Dict[str, Any]]:
        if conn is not None:
            cur = conn.execute("SELECT * FROM check_runs")
            out: Dict[str, Dict[str, Any]] = {}
            for r in cur.fetchall():
                d = dict(r)
                d["summary"] = _decode_json(d.get("summary"), {})
                out[d["layer"]] = d
            return out
        with self._lock:
            c = self._connect()
            try:
                return self.get_check_runs(conn=c)
            finally:
                c.close()

    def try_start_run(self, layer: str, stale_sec: int = RUN_STALE_SEC) -> bool:
        """原子标记某层检查开始；若已在运行则返回 False（防重入）。

        ★ 进程被杀 / 容器重启 / OOM 时 finish_run 不会执行，`running` 会永久留在 1，
          那一层之后就再也跑不了（接口一直回 409 busy，用户看到的只有「正在进行中」）。
          这里把「开始了但超过 RUN_STALE_SEC 还没结束」当成残留，直接接管。
          阈值远大于最慢一层的实测耗时（scan-disk 30–60 s），不会误抢正常任务。
        """
        now = int(time.time())
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "UPDATE check_runs SET running = 1, started_at = ?, last_error = '' "
                    "WHERE layer = ? AND (running = 0 OR started_at < ?)",
                    (now, layer, now - int(stale_sec)),
                )
                conn.commit()
                return cur.rowcount > 0
            finally:
                conn.close()

    def finish_run(
        self,
        layer: str,
        duration_ms: int,
        summary: Optional[Dict[str, Any]] = None,
        error: str = "",
    ) -> None:
        now = int(time.time())
        with self._lock:
            conn = self._connect()
            try:
                conn.execute(
                    "UPDATE check_runs SET running = 0, finished_at = ?, duration_ms = ?, "
                    "summary = ?, last_error = ? WHERE layer = ?",
                    (
                        now,
                        int(duration_ms),
                        _encode_json(summary or {}, "{}"),
                        str(error or ""),
                        layer,
                    ),
                )
                conn.commit()
            finally:
                conn.close()

    # ---- 文件级身份追踪表 CRUD（Mode A：移动/打散自愈 + 主动删除识别） ----

    @staticmethod
    def _to_sqlite_i64(v: Any) -> int:
        """将可能超过有符号 64 位上限的 NTFS st_ino/st_dev 无损映射为 SQLite INTEGER。"""
        n = int(v or 0)
        if n > 0x7FFFFFFFFFFFFFFF:
            return (n & 0xFFFFFFFFFFFFFFFF) - 0x10000000000000000
        if n < -0x8000000000000000:
            return ((n & 0xFFFFFFFFFFFFFFFF) + 0x8000000000000000) % 0x10000000000000000 - 0x8000000000000000
        return n

    @staticmethod
    def _from_sqlite_i64(v: Any) -> int:
        """将负的 SQLite INTEGER 还原为无符号 64 位整数（非负值保持不变）。"""
        n = int(v or 0)
        return n + 0x10000000000000000 if n < 0 else n

    @classmethod
    def _decode_file_track(cls, row: Any) -> Dict[str, Any]:
        d = dict(row)
        d["st_dev"] = cls._from_sqlite_i64(d.get("st_dev"))
        d["st_ino"] = cls._from_sqlite_i64(d.get("st_ino"))
        d["media_ino"] = cls._from_sqlite_i64(d.get("media_ino"))
        return d

    def get_file_tracks(self, resource_id: str) -> List[Dict[str, Any]]:
        """返回某条资源下所有被追踪文件的明细（按 file_index / orig_rel 排序）。"""
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT * FROM resource_file_track WHERE resource_id = ? "
                    "ORDER BY file_index ASC, orig_rel ASC",
                    (resource_id,),
                )
                return [self._decode_file_track(r) for r in cur.fetchall()]
            finally:
                conn.close()

    def get_all_file_tracks(self) -> Dict[str, List[Dict[str, Any]]]:
        """一次性加载全部文件追踪记录（按 resource_id 分组）。"""
        out: Dict[str, List[Dict[str, Any]]] = {}
        with self._lock:
            conn = self._connect()
            try:
                cur = conn.execute(
                    "SELECT * FROM resource_file_track ORDER BY resource_id, file_index ASC, orig_rel ASC"
                )
                for r in cur.fetchall():
                    d = self._decode_file_track(r)
                    out.setdefault(d["resource_id"], []).append(d)
                return out
            finally:
                conn.close()

    def upsert_file_tracks(self, resource_id: str, rows: List[Dict[str, Any]]) -> int:
        """批量写入/更新某资源的文件身份记录。"""
        if not rows:
            return 0
        now = int(time.time())
        with self._lock:
            conn = self._connect()
            try:
                n = 0
                for r in rows:
                    orig_rel = normalize_path(r.get("orig_rel") or "")
                    if not orig_rel:
                        continue
                    conn.execute(
                        "INSERT INTO resource_file_track ("
                        "  resource_id, file_index, orig_rel, size, st_dev, st_ino, media_ino, fast_hash, "
                        "  vault_path, media_path, state, trash_path, ignored, note, updated_at"
                        ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                        "ON CONFLICT(resource_id, orig_rel) DO UPDATE SET "
                        "  file_index=excluded.file_index, size=excluded.size, "
                        "  st_dev=excluded.st_dev, st_ino=excluded.st_ino, "
                        "  media_ino=CASE WHEN excluded.media_ino != 0 THEN excluded.media_ino ELSE resource_file_track.media_ino END, "
                        "  fast_hash=CASE WHEN excluded.fast_hash != '' THEN excluded.fast_hash ELSE resource_file_track.fast_hash END, "
                        "  vault_path=excluded.vault_path, media_path=excluded.media_path, "
                        "  state=excluded.state, trash_path=excluded.trash_path, "
                        "  ignored=excluded.ignored, note=excluded.note, updated_at=excluded.updated_at",
                        (
                            resource_id,
                            int(r.get("file_index") if r.get("file_index") is not None else -1),
                            orig_rel,
                            int(r.get("size") or 0),
                            self._to_sqlite_i64(r.get("st_dev") or 0),
                            self._to_sqlite_i64(r.get("st_ino") or 0),
                            self._to_sqlite_i64(r.get("media_ino") or 0),
                            str(r.get("fast_hash") or ""),
                            normalize_path(r.get("vault_path") or ""),
                            normalize_path(r.get("media_path") or ""),
                            str(r.get("state") or "ok"),
                            normalize_path(r.get("trash_path") or ""),
                            1 if r.get("ignored") else 0,
                            str(r.get("note") or ""),
                            int(r.get("updated_at") or now),
                        ),
                    )
                    n += 1
                conn.commit()
                return n
            finally:
                conn.close()

    def delete_file_tracks(self, resource_id: str) -> None:
        with self._lock:
            conn = self._connect()
            try:
                conn.execute("DELETE FROM resource_file_track WHERE resource_id = ?", (resource_id,))
                conn.commit()
            finally:
                conn.close()


_DEFAULT_LEDGER: Optional[ResourceLedger] = None
_DEFAULT_LOCK = threading.Lock()


def get_default_ledger(state_dir: Optional[str] = None) -> ResourceLedger:
    """获取进程级默认账本实例（默认落盘于 STATE_DIR/resources.db）。"""
    global _DEFAULT_LEDGER
    if state_dir:
        return ResourceLedger(os.path.join(state_dir, "resources.db"))
    with _DEFAULT_LOCK:
        if _DEFAULT_LEDGER is None:
            try:
                import organizer
                sdir = organizer.STATE_DIR
            except Exception:
                sdir = os.environ.get("STATE_DIR", "/data/.finder")
            _DEFAULT_LEDGER = ResourceLedger(os.path.join(sdir, "resources.db"))
        return _DEFAULT_LEDGER
