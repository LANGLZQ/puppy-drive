"""小狗网盘核心：本地文件管理、分享记录、回收站、配额、版本、可选局域网 HTTP。纯标准库。

诚实说明：这是本地网盘管理工具，不是 Nextcloud 那样的多用户服务器；
无账号体系、无 WebDAV、无块级去重、无在线协作。HTTP 服务默认关闭，
开启后局域网内任何人都能浏览/下载（只读），开启时必须明示风险。
"""
import hashlib, html, json, math, mimetypes, os, re, secrets, shutil, stat, threading, time, zipfile
from datetime import datetime
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CATEGORIES = {"图片": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"},
              "视频": {".mp4", ".mkv", ".avi", ".mov", ".webm"},
              "音频": {".mp3", ".wav", ".flac", ".ogg", ".m4a"},
              "文档": {".pdf", ".doc", ".docx", ".txt", ".md", ".xls", ".xlsx", ".ppt", ".pptx"},
              "压缩包": {".zip", ".rar", ".7z", ".tar", ".gz"}}


TEXT_EXTS = {".txt", ".md", ".log", ".csv", ".json", ".py", ".js", ".html", ".xml",
             ".ini", ".cfg", ".yaml", ".yml", ".toml"}
# HTTP 内联预览只允许安全类型（排除 html/svg 等可执行脚本的类型，防存储型 XSS）
PREVIEW_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".pdf",
                ".txt", ".md", ".mp3", ".wav", ".ogg", ".mp4", ".webm"}

# 版本稀疏保留档位（学 Nextcloud versions 按年龄稀疏化，只学语义自写）：
# (年龄下限秒, 年龄上限秒或 None, 窗口秒, 档位说明)。窗口按版本时间戳
# 对齐（timestamp // 窗口秒），每窗口只留最新一份——与 Syncthing staggered
# 「每区间留最旧一份」口径相反，本项目选 Nextcloud 口径并在报告中明示。
STAGGERED_BANDS = [
    (0, 1, 1, "首1秒：每1秒窗口留最新1个"),
    (1, 10, 2, "首10秒：每2秒窗口留最新1个"),
    (10, 60, 10, "首1分钟：每10秒窗口留最新1个"),
    (60, 3600, 60, "首1小时：每1分钟窗口留最新1个"),
    (3600, 86400, 3600, "首24小时：每1小时窗口留最新1个"),
    (86400, 30 * 86400, 86400, "首30天：每1天窗口留最新1个"),
    (30 * 86400, None, 7 * 86400, "30天后：每7天窗口留最新1个"),
]
# 版本文件名：<YYYYMMDDHHMMSS>_<毫秒3位>_<原文件名>（_save_version 生成，
# 本地时间、无时区标记）。解析不了的版本文件一律不删、计数明示。
_VERSION_NAME_RE = re.compile(r"^(\d{14})_(\d{3})_(.+)$")


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 256), b""):
            h.update(chunk)
    return h.hexdigest()


def category_of(name):
    ext = Path(name).suffix.lower()
    for cat, exts in CATEGORIES.items():
        if ext in exts:
            return cat
    return "其他"


class Drive:
    def __init__(self, data_dir=None):
        self.data_dir = Path(data_dir or Path.home() / ".puppy-drive")
        self.root = self.data_dir / "files"
        self.trash_dir = self.data_dir / ".trash"
        self.versions_dir = self.data_dir / ".versions"
        for d in (self.root, self.trash_dir, self.versions_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.meta_path = self.data_dir / "meta.json"
        # 内容哈希基线独立存 data_dir（不在 files 区，不会被自己扫进去；
        # 回收站/版本区也不在基线范围内，范围明示只含 files 区普通文件）
        self.baseline_path = self.data_dir / "hash-baseline.json"
        self.meta = {"quota_bytes": 0, "shares": [], "trash": [],
                     "favorites": [], "activity": []}  # quota 0=不限
        if self.meta_path.exists():
            try:
                self.meta.update(json.loads(self.meta_path.read_text(encoding="utf-8")))
            except (ValueError, OSError):
                pass
        for k, v in (("shares", []), ("trash", []), ("favorites", []), ("activity", [])):
            if not isinstance(self.meta.get(k), list):
                self.meta[k] = v
        self._server = None
        self._server_thread = None

    def _save_meta(self):
        self.meta_path.write_text(json.dumps(self.meta, ensure_ascii=False, indent=2),
                                  encoding="utf-8")

    def _log(self, action, path=""):
        """活动日志（学 Google Drive Activity / Nextcloud activity），最多留 500 条。"""
        self.meta["activity"].append(
            {"action": action, "path": str(path), "at": time.time()})
        self.meta["activity"] = self.meta["activity"][-500:]
        self._save_meta()

    def list_activity(self, limit=50):
        return list(reversed(self.meta["activity"][-max(1, int(limit)):]))

    def _remap_paths(self, old_rel, new_rel):
        """重命名/移动后，收藏与分享记录跟着走，不留失效路径。"""
        def remap(p):
            if p == old_rel:
                return new_rel
            if p.startswith(old_rel + "/"):
                return new_rel + p[len(old_rel):]
            return p
        self.meta["favorites"] = [remap(p) for p in self.meta["favorites"]]
        for s in self.meta["shares"]:
            s["path"] = remap(s["path"])

    def resolve(self, rel=""):
        """把相对路径解析到根目录内，拒绝 ../ 逃逸与绝对路径。"""
        rel = str(rel or "").replace("\\", "/").lstrip("/")
        target = (self.root / rel).resolve() if rel else self.root.resolve()
        root = self.root.resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"路径逃逸被拒绝: {rel}")
        return target

    def _rel(self, path):
        return str(Path(path).resolve().relative_to(self.root.resolve())).replace(os.sep, "/")

    # ---------- 文件管理 ----------
    def list_dir(self, rel=""):
        folder = self.resolve(rel)
        if not folder.is_dir():
            raise ValueError(f"目录不存在: {rel}")
        out = []
        for p in sorted(folder.iterdir(), key=lambda x: (x.is_file(), x.name.lower())):
            out.append({"name": p.name, "path": self._rel(p), "is_dir": p.is_dir(),
                        "size": p.stat().st_size if p.is_file() else 0,
                        "category": category_of(p.name) if p.is_file() else "文件夹",
                        "starred": self._rel(p) in self.meta["favorites"],
                        "modified_at": p.stat().st_mtime})
        return out

    def mkdir(self, rel):
        folder = self.resolve(rel)
        if folder.exists():
            raise ValueError("已存在同名文件或文件夹")
        folder.mkdir(parents=True)
        self._log("新建文件夹", self._rel(folder))
        return self._rel(folder)

    def stats(self):
        total, count, cats = 0, 0, {}
        for p in self.root.rglob("*"):
            if p.is_file():
                size = p.stat().st_size; total += size; count += 1
                c = category_of(p.name)
                cats[c] = cats.get(c, 0) + size
        quota = self.meta.get("quota_bytes", 0)
        def _dir_bytes(d):
            return sum(p.stat().st_size for p in d.rglob("*") if p.is_file()) \
                if d.is_dir() else 0
        return {"total_bytes": total, "file_count": count, "categories": cats,
                "quota_bytes": quota,
                "trash_bytes": _dir_bytes(self.trash_dir),
                "versions_bytes": _dir_bytes(self.versions_dir),
                "quota_used_percent": round(total * 100 / quota, 1) if quota else 0}

    def largest_files(self, limit=20):
        """大文件排行（学 Google Drive Storage 清理 / 存储分析），只报告不删。"""
        files = [{"name": p.name, "path": self._rel(p), "size": p.stat().st_size,
                  "category": category_of(p.name), "modified_at": p.stat().st_mtime}
                 for p in self.root.rglob("*") if p.is_file()]
        return sorted(files, key=lambda x: -x["size"])[:max(1, int(limit))]

    def find_duplicates(self):
        """同内容重复组：先按大小分组再算 SHA-256（学 Dropbox/阿里云盘重复清理）。
        只报告不自动删；要删请走 delete 进回收站。"""
        by_size = {}
        for p in self.root.rglob("*"):
            if p.is_file() and p.stat().st_size > 0:
                by_size.setdefault(p.stat().st_size, []).append(p)
        groups = []
        for size, paths in by_size.items():
            if len(paths) < 2:
                continue
            by_hash = {}
            for p in paths:
                by_hash.setdefault(_sha256_file(p), []).append(self._rel(p))
            for digest, rels in by_hash.items():
                if len(rels) > 1:
                    groups.append({"sha256": digest, "size": size,
                                   "paths": sorted(rels),
                                   "wasted_bytes": size * (len(rels) - 1)})
        return sorted(groups, key=lambda g: -g["wasted_bytes"])

    def file_info(self, rel):
        p = self.resolve(rel)
        if not p.exists():
            raise FileNotFoundError(f"不存在: {rel}")
        info = {"name": p.name, "path": self._rel(p) if p != self.root.resolve() else "",
                "is_dir": p.is_dir(), "category": category_of(p.name) if p.is_file() else "文件夹",
                "starred": rel.strip("/") in self.meta["favorites"],
                "modified_at": p.stat().st_mtime}
        if p.is_file():
            info["size"] = p.stat().st_size
            info["sha256"] = _sha256_file(p)
        else:
            files = [x for x in p.rglob("*") if x.is_file()]
            info["size"] = sum(x.stat().st_size for x in files)
            info["file_count"] = len(files)
        return info

    # ---------- 内容哈希基线（防静默损坏 / bit rot scrub） ----------
    # 学 backup.mrplanb.com（sha256sum 清单、ZFS/Btrfs scrub、restic check
    # --read-data、borg check --verify-data）、hvr.biz（分块哈希）、
    # skills.lc（基线 manifest、只查容器不够须读数据）、runbook.academy
    # （完整性分层、合法写入的损坏存储层查不出）：先在已知良好时建
    # SHA-256 基线清单，之后定期全读重算对比，才能发现静默损坏；
    # 基线更新必须显式确认，绝不自动把损坏/变化当新基线。
    def _scan_files_for_hash(self):
        """扫描 files 区普通文件并全读算 SHA-256（只读）。

        符号链接一律不跟随（沿用 integrity 根外链接不跟随口径并更严：
        指向根内也不跟随，避免重复计数/逃逸），断链、非普通文件、读不了
        的都跳过并在 skipped 里计数明示。基线文件本身在 data_dir、
        回收站/版本区不在 files 区，天然不纳入。返回
        (entries{rel:{sha256,size}}, skipped[{path,detail,reason}])。"""
        entries, skipped = {}, []
        root = self.root.resolve()

        def on_error(e):
            skipped.append({"path": ".", "reason": "unreadable",
                            "detail": f"目录无法读取: {e}"})

        for dirpath, dirnames, filenames in os.walk(self.root, onerror=on_error):
            base = Path(dirpath)
            for name in list(dirnames):
                p = base / name
                if p.is_symlink():
                    rel = str(p.relative_to(self.root)).replace(os.sep, "/")
                    if not p.exists():
                        reason, detail = "broken_symlink", "断裂的符号链接（指向不存在的目标），未跟随"
                    else:
                        try:
                            p.resolve().relative_to(root)
                            reason, detail = "symlink", "目录符号链接，未跟随进入"
                        except ValueError:
                            reason, detail = "outside_symlink", "符号链接指向网盘根目录之外，未跟随"
                    skipped.append({"path": rel, "reason": reason, "detail": detail})
                    dirnames.remove(name)  # 双保险：绝不进入链接目录
            for name in filenames:
                p = base / name
                rel = str(p.relative_to(self.root)).replace(os.sep, "/")
                if p.is_symlink():
                    if not p.exists():
                        reason, detail = "broken_symlink", "断裂的符号链接（指向不存在的目标），未跟随"
                    else:
                        try:
                            p.resolve().relative_to(root)
                            reason, detail = "symlink", "符号链接，未跟随读取（只纳入普通文件）"
                        except ValueError:
                            reason, detail = "outside_symlink", "符号链接指向网盘根目录之外，未跟随"
                    skipped.append({"path": rel, "reason": reason, "detail": detail})
                    continue
                try:
                    mode = p.lstat().st_mode
                except OSError as e:
                    skipped.append({"path": rel, "reason": "unreadable",
                                    "detail": f"无法 stat: {e}"})
                    continue
                if not stat.S_ISREG(mode):
                    skipped.append({"path": rel, "reason": "non_regular",
                                    "detail": "不是普通文件（管道/设备等），未读取"})
                    continue
                try:
                    h, size = hashlib.sha256(), 0
                    with open(p, "rb") as f:
                        for chunk in iter(lambda: f.read(1024 * 256), b""):
                            h.update(chunk); size += len(chunk)
                except OSError as e:
                    skipped.append({"path": rel, "reason": "unreadable",
                                    "detail": f"无法全读计算哈希: {e}"})
                    continue
                entries[rel] = {"sha256": h.hexdigest(), "size": size}
        return entries, skipped

    def _load_hash_baseline(self):
        """读基线。返回 (data, error)：无基线 (None, None)；
        基线损坏/格式不对 (None, 错误说明)，绝不假装健康。"""
        if not self.baseline_path.is_file():
            return None, None
        try:
            data = json.loads(self.baseline_path.read_text(encoding="utf-8"))
        except (ValueError, OSError) as e:
            return None, f"哈希基线文件损坏，无法解析（{e}）：{self.baseline_path}"
        try:
            if not isinstance(data, dict) or data.get("version") != 1 \
                    or data.get("algorithm") != "sha256" \
                    or not isinstance(data.get("recorded_at"), (int, float)) \
                    or not isinstance(data.get("files"), list):
                raise ValueError("缺少 version/algorithm/recorded_at/files 或取值不对")
            seen = set()
            for entry in data["files"]:
                if not isinstance(entry, dict):
                    raise ValueError("files 条目不是对象")
                path, digest, size = (entry.get("path"), entry.get("sha256"),
                                      entry.get("size"))
                if not isinstance(path, str) or not path or path.startswith("/") \
                        or "\\" in path or ".." in path.split("/"):
                    raise ValueError(f"条目路径不合法: {path!r}")
                if path in seen:
                    raise ValueError(f"条目路径重复: {path}")
                seen.add(path)
                if not isinstance(digest, str) or len(digest) != 64 \
                        or any(c not in "0123456789abcdef" for c in digest):
                    raise ValueError(f"条目 sha256 不合法: {path}")
                if not isinstance(size, int) or isinstance(size, bool) or size < 0:
                    raise ValueError(f"条目 size 不合法: {path}")
        except ValueError as e:
            return None, f"哈希基线格式不对（{e}）：{self.baseline_path}"
        return data, None

    def record_hash_baseline(self, force=False):
        """在已知良好时建 SHA-256 基线清单（范围只含 files 区普通文件，
        不含基线文件本身/回收站/版本区），原子写（临时文件 + replace）。

        已有基线时默认拒绝覆盖：须显式 force=True（CLI --yes）才重建，
        并报告旧基线时间与文件数。绝不自动把当前状态（含可能的损坏）
        当新基线——重建前请先 verify 并人工确认 changed 是合法修改。"""
        previous = None
        if self.baseline_path.is_file():
            old, err = self._load_hash_baseline()
            if old is not None:
                previous = {"recorded_at": old["recorded_at"],
                            "file_count": len(old["files"])}
                old_desc = (f"旧基线记录于 {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(old['recorded_at']))}，"
                            f"含 {len(old['files'])} 个文件")
            else:
                previous = {"invalid": True, "detail": err}
                old_desc = f"已有基线但已损坏（{err}）"
            if not force:
                raise ValueError(
                    f"已有哈希基线，拒绝覆盖（{old_desc}）。"
                    "请先 baseline verify 核对，人工确认变化合法后，"
                    "再用 force/--yes 显式重建；绝不自动把变化当新基线。")
        entries, skipped = self._scan_files_for_hash()
        now = time.time()
        data = {"version": 1, "algorithm": "sha256", "scope": "files",
                "recorded_at": now,
                "file_count": len(entries),
                "total_bytes": sum(e["size"] for e in entries.values()),
                "skipped_count": len(skipped),
                "files": [{"path": rel, "sha256": e["sha256"], "size": e["size"]}
                          for rel, e in sorted(entries.items())]}
        # 原子写：同目录临时文件写完 fsync 后 replace，崩溃不留半截基线
        tmp = self.data_dir / f".hash-baseline.json.tmp-{os.getpid()}"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(json.dumps(data, ensure_ascii=False, indent=2))
                f.flush(); os.fsync(f.fileno())
            os.replace(tmp, self.baseline_path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        self._log("记录哈希基线", f"{len(entries)} 个文件")
        return {"ok": True, "baseline_path": str(self.baseline_path),
                "scope": "files（只含 files 区普通文件，不含基线文件本身/回收站/版本区）",
                "recorded_at": now, "file_count": len(entries),
                "total_bytes": data["total_bytes"],
                "skipped_count": len(skipped), "skipped": skipped,
                "replaced": previous is not None, "previous": previous,
                "notes": ["基线应在内容已知良好时建立；之后定期 baseline verify 全读对比",
                          "符号链接/非普通文件/读不了的已跳过并计数，未纳入基线"]}

    def verify_hash_baseline(self):
        """只读 scrub：全读重算 files 区普通文件 SHA-256 与基线对比。

        分组 ok/changed/missing/new/unreadable（另 skipped 为未纳入基线
        的根内符号链接，明示但不算损坏）。验证绝不修改基线或任何文件，
        changed 只报告不自动修复/不自动更新基线；合法修改也会报
        changed，须人工确认后才显式重建基线。无基线/基线损坏明示报错，
        不假装健康。"""
        groups = {k: [] for k in ("ok", "changed", "missing", "new",
                                  "unreadable", "skipped")}
        base = {"read_only": True, "baseline_path": str(self.baseline_path),
                "scope": "files（只含 files 区普通文件，不含基线文件本身/回收站/版本区）",
                "groups": groups,
                "counts": {k: 0 for k in groups},
                "baseline_recorded_at": None, "baseline_file_count": 0,
                "baseline_total_bytes": 0, "total_bytes": 0,
                "checked_at": time.time()}
        data, err = self._load_hash_baseline()
        if data is None:
            if err is None:
                base.update(ok=False, status="no_baseline", has_baseline=False,
                            error="无哈希基线：尚未建立基线，查不出静默损坏。"
                                  "请先在内容已知良好时运行 baseline record 建基线，"
                                  "之后定期 baseline verify 全读对比。")
            else:
                base.update(ok=False, status="invalid_baseline",
                            has_baseline=True, error=err)
            base["notes"] = ["只读验证：未修改基线或任何文件",
                             "无可用基线时不假装健康"]
            return base
        baseline = {e["path"]: e for e in data["files"]}
        entries, skipped = self._scan_files_for_hash()
        for rel in sorted(baseline):
            old = baseline[rel]
            if rel in entries:
                cur = entries[rel]
                if cur["sha256"] == old["sha256"] and cur["size"] == old["size"]:
                    groups["ok"].append({"path": rel, "size": cur["size"],
                                         "sha256": cur["sha256"]})
                else:
                    groups["changed"].append({
                        "path": rel, "baseline_size": old["size"],
                        "current_size": cur["size"],
                        "size_changed": cur["size"] != old["size"],
                        "baseline_sha256": old["sha256"],
                        "current_sha256": cur["sha256"],
                        "detail": "内容与基线不符（哈希已变"
                                  + ("，大小也变了" if cur["size"] != old["size"]
                                     else "，大小未变，可能是静默损坏或合法修改")
                                  + "）；只报告不自动修复/不自动更新基线，"
                                    "人工确认合法后才可显式重建基线"})
            # 不在 entries 里：可能是真丢了，也可能在 skipped（见下）
        skipped_paths = set()
        for s in skipped:
            skipped_paths.add(s["path"])
            if s["path"] in baseline:
                groups["unreadable"].append(
                    {"path": s["path"],
                     "detail": f"基线内文件现在无法全读验证：{s['detail']}"})
            elif s["reason"] == "symlink":
                groups["skipped"].append(s)  # 根内链接本就未纳入，不算损坏
            else:
                groups["unreadable"].append(
                    {"path": s["path"], "detail": s["detail"]})
        for rel in sorted(baseline):
            if rel not in entries and rel not in skipped_paths:
                groups["missing"].append(
                    {"path": rel, "baseline_size": baseline[rel]["size"],
                     "baseline_sha256": baseline[rel]["sha256"],
                     "detail": "基线里有、现在 files 区没有（被删/移走/改名）"})
        for rel in sorted(entries):
            if rel not in baseline:
                groups["new"].append(
                    {"path": rel, "size": entries[rel]["size"],
                     "sha256": entries[rel]["sha256"],
                     "detail": "基线建立后新增，未纳入基线（不算损坏；"
                               "确认内容良好后显式重建基线纳入）"})
        counts = {k: len(v) for k, v in groups.items()}
        bad = counts["changed"] + counts["missing"] + counts["unreadable"]
        base.update(ok=bad == 0,
                    status="ok" if bad == 0 else "issues_found",
                    has_baseline=True, error=None,
                    counts=counts,
                    baseline_recorded_at=data["recorded_at"],
                    baseline_file_count=len(baseline),
                    baseline_total_bytes=sum(e["size"] for e in baseline.values()),
                    total_bytes=sum(e["size"] for e in entries.values()),
                    notes=["只读全读验证（scrub）：未修改基线或任何文件",
                           "changed 只报告，不自动修复、不自动更新基线；"
                           "合法修改也会报 changed，须人工确认后才显式重建基线",
                           "new 是基线后新增文件，不算损坏，但未受基线保护"])
        return base

    def integrity_check(self):
        """只读完整性体检（学 Seafile fsck 默认只读报告、Nextcloud integrity
        按类型分组）：核对分享/收藏/回收站引用是否悬空、回收站与版本区孤儿
        文件、空文件/不可读文件、配额与实际占用对账。

        只报告，绝不自动修复或删除（不写 meta、不记活动日志、不动任何
        文件）；修不修、删不删由用户看报告后自己决定。内容哈希基线：
        有基线时全读重算对比（scrub），changed/missing 纳入
        content_changed/content_missing 分组；无基线时在报告里明示
        未建基线查不出静默损坏（不算问题、不假装已查）。不可读仍只
        试开读 1 字节（基线校验除外，它全读）。空文件/孤儿版本也可能
        是用户有意保留，只提示确认。"""
        issues = {k: [] for k in ("missing_reference", "orphan", "empty",
                                  "unreadable", "quota_exceeded",
                                  "duplicate_reference", "invalid_meta",
                                  "content_changed", "content_missing",
                                  "invalid_baseline")}

        def add(kind, **fields):
            issues[kind].append(fields)

        # meta.json 本身是否可解析（损坏时 __init__ 会静默回退默认值，
        # 分享/收藏记录等于丢失，必须在报告里明说，不能装健康）
        if self.meta_path.is_file():
            try:
                parsed = json.loads(self.meta_path.read_text(encoding="utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("meta.json 不是对象")
                for k in ("shares", "trash", "favorites", "activity"):
                    if k in parsed and not isinstance(parsed[k], list):
                        add("invalid_meta", path="meta.json",
                            detail=f"{k} 不是列表，已按空列表处理")
            except (ValueError, OSError) as e:
                add("invalid_meta", path="meta.json",
                    detail=f"meta.json 无法解析（{e}），分享/收藏/回收站记录可能已丢失")

        # ---- 扫描三区文件：空 / 不可读 / 实际占用 ----
        def scan_area(base, area, prefix):
            """返回 (文件清单[{path,size}], 总字节)。path 为展示路径。"""
            found, total = [], 0
            if not base.is_dir():
                return found, total

            def on_error(e):
                add("unreadable", area=area, path=prefix or ".",
                    detail=f"目录无法读取: {e}")

            for dirpath, dirnames, filenames in os.walk(base, onerror=on_error):
                for name in list(dirnames):
                    p = Path(dirpath) / name
                    if p.is_symlink() and not p.exists():
                        add("unreadable", area=area,
                            path=prefix + str(p.relative_to(base)).replace(os.sep, "/"),
                            detail="断裂的符号链接（指向不存在的目标）")
                    elif p.is_symlink() and area == "files":
                        try:
                            p.resolve().relative_to(self.root.resolve())
                        except ValueError:
                            add("unreadable", area=area,
                                path=prefix + str(p.relative_to(base)).replace(os.sep, "/"),
                                detail="符号链接指向网盘根目录之外，未跟随读取")
                for name in filenames:
                    p = Path(dirpath) / name
                    rel = str(p.relative_to(base)).replace(os.sep, "/")
                    shown = prefix + rel
                    try:
                        mode = p.lstat().st_mode
                    except OSError as e:
                        add("unreadable", area=area, path=shown,
                            detail=f"无法 stat: {e}")
                        continue
                    if p.is_symlink():
                        if not p.exists():
                            add("unreadable", area=area, path=shown,
                                detail="断裂的符号链接（指向不存在的目标）")
                            continue
                        if area == "files":
                            try:
                                p.resolve().relative_to(self.root.resolve())
                            except ValueError:
                                add("unreadable", area=area, path=shown,
                                    detail="符号链接指向网盘根目录之外，未跟随读取")
                                continue
                    if not stat.S_ISREG(mode) and not p.is_file():
                        add("unreadable", area=area, path=shown,
                            detail="不是普通文件（管道/设备等），未读取")
                        continue
                    try:
                        size = p.stat().st_size
                    except OSError as e:
                        add("unreadable", area=area, path=shown,
                            detail=f"无法 stat: {e}")
                        continue
                    found.append({"path": shown, "rel": rel, "size": size})
                    total += size
                    if size == 0:
                        add("empty", area=area, path=shown,
                            detail="空文件（0 字节，可能是有意保留，请确认）")
                    try:
                        with open(p, "rb") as f:
                            f.read(1)
                    except OSError as e:
                        add("unreadable", area=area, path=shown,
                            detail=f"无法打开读取: {e}")
            return found, total

        root_files, total_bytes = scan_area(self.root, "files", "")
        trash_files, trash_bytes = scan_area(self.trash_dir, "trash", ".trash/")
        version_files, versions_bytes = scan_area(
            self.versions_dir, "versions", ".versions/")

        # ---- meta 引用是否悬空 ----
        def check_ref(source, raw_path, need_file, **extra):
            if not isinstance(raw_path, str) or not raw_path.strip("/"):
                add("missing_reference", source=source, path=str(raw_path),
                    detail="引用路径为空或格式不对", **extra)
                return False
            try:
                target = self.resolve(raw_path)
            except ValueError:
                add("missing_reference", source=source, path=raw_path,
                    detail="引用路径不合法（逃逸网盘根目录）", **extra)
                return False
            if need_file and not target.is_file():
                add("missing_reference", source=source, path=raw_path,
                    detail="指向的文件不存在", **extra)
                return False
            if not need_file and not target.exists():
                add("missing_reference", source=source, path=raw_path,
                    detail="指向的文件/文件夹不存在", **extra)
                return False
            return True

        seen_tokens = set()
        for s in self.meta["shares"]:
            if not isinstance(s, dict):
                add("missing_reference", source="share", path=str(s),
                    detail="分享记录格式不对")
                continue
            token = s.get("token")
            if token in seen_tokens:
                add("duplicate_reference", source="share",
                    path=str(s.get("path", "")), detail="分享 token 重复")
            seen_tokens.add(token)
            check_ref("share", s.get("path"), need_file=True)
        seen_favorites = set()
        for fav in self.meta["favorites"]:
            if fav in seen_favorites:
                add("duplicate_reference", source="favorite", path=str(fav),
                    detail="收藏记录重复")
            seen_favorites.add(fav)
            check_ref("favorite", fav, need_file=False)

        referenced_trash, seen_trash_ids = set(), set()
        for item in self.meta["trash"]:
            if not isinstance(item, dict):
                add("missing_reference", source="trash", path=str(item),
                    detail="回收站记录格式不对")
                continue
            if item.get("id") in seen_trash_ids:
                add("duplicate_reference", source="trash",
                    path=str(item.get("original_path", "")),
                    detail="回收站 id 重复")
            seen_trash_ids.add(item.get("id"))
            stored = item.get("stored")
            if (not isinstance(stored, str) or not stored
                    or "/" in stored or "\\" in stored
                    or stored in (".", "..")):
                add("missing_reference", source="trash",
                    path=str(item.get("original_path", "")),
                    detail=f"回收站存储名不合法: {stored!r}")
            else:
                if stored in referenced_trash:
                    add("duplicate_reference", source="trash",
                        path=str(item.get("original_path", "")),
                        detail=f"多条回收站记录指向同一存储文件 {stored}")
                referenced_trash.add(stored)
                if not (self.trash_dir / stored).exists():
                    add("missing_reference", source="trash",
                        path=str(item.get("original_path", "")),
                        detail=f"回收站文件已丢失（.trash/{stored} 不存在，无法恢复）")
            orig = item.get("original_path")
            if isinstance(orig, str) and orig.strip("/"):
                try:
                    self.resolve(orig)
                except ValueError:
                    add("missing_reference", source="trash", path=orig,
                        detail="回收站原路径不合法（逃逸网盘根目录）")

        # ---- 孤儿：回收站顶层无记录引用 / 版本区无主文件 ----
        if self.trash_dir.is_dir():
            for entry in sorted(self.trash_dir.iterdir()):
                if entry.name not in referenced_trash:
                    try:
                        size = (entry.stat().st_size if entry.is_file() else
                                sum(p.stat().st_size for p in entry.rglob("*")
                                    if p.is_file()))
                    except OSError:
                        size = 0
                    add("orphan", area="trash", path=f".trash/{entry.name}",
                        size=size,
                        detail="回收站里有文件但 meta 无对应记录（无法通过回收站恢复）")
        for vf in version_files:
            parts = vf["rel"].split("/")
            if len(parts) < 2:
                add("orphan", area="versions", path=vf["path"], size=vf["size"],
                    detail="版本区散落文件，不属于任何文件的版本目录")
                continue
            owner_rel = "/".join(parts[:-1])
            try:
                owner = self.resolve(owner_rel)
            except ValueError:
                owner = None
            if owner is None or not owner.is_file():
                add("orphan", area="versions", path=vf["path"], size=vf["size"],
                    detail=f"版本的主文件已不存在（{owner_rel}），可能是有意保留的历史版本")
            elif not parts[-1].endswith("_" + owner.name):
                add("orphan", area="versions", path=vf["path"], size=vf["size"],
                    detail=f"版本文件名与主文件 {owner_rel} 不对应")
        if self.versions_dir.is_dir():
            for dirpath, dirnames, filenames in os.walk(self.versions_dir):
                if Path(dirpath) != self.versions_dir and not dirnames \
                        and not filenames:
                    rel = str(Path(dirpath).relative_to(
                        self.versions_dir)).replace(os.sep, "/")
                    add("orphan", area="versions", path=f".versions/{rel}",
                        size=0, detail="空的版本目录（无任何版本文件）")

        # ---- 配额对账（实际占用只算网盘根目录，与 stats 口径一致；
        # 回收站/版本占用单独列出，不占配额）----
        quota = self.meta.get("quota_bytes", 0)
        if not isinstance(quota, (int, float)) or quota < 0:
            add("quota_exceeded", path="meta.json",
                detail=f"配额值不合法: {quota!r}")
            quota = 0
        quota = int(quota)
        over = max(0, total_bytes - quota) if quota else 0
        if over:
            add("quota_exceeded", path="",
                detail=f"实际占用 {total_bytes} 字节超出配额 {quota} 字节"
                       f"（超 {over} 字节；回收站/版本占用不计入配额）")

        # ---- 内容哈希基线 scrub（只读全读对比，绝不更新基线）----
        notes = ["只读体检：只报告，绝不自动修复或删除",
                 "空文件/孤儿版本可能是有意保留，只提示确认"]
        verify = self.verify_hash_baseline()
        hash_baseline = {"present": verify["has_baseline"],
                         "status": verify["status"],
                         "baseline_path": verify["baseline_path"],
                         "recorded_at": verify["baseline_recorded_at"],
                         "file_count": verify["baseline_file_count"],
                         "counts": verify["counts"]}
        if verify["status"] == "no_baseline":
            notes.append("未建内容哈希基线，查不出内容被悄悄改坏（静默损坏）；"
                         "先 baseline record 建基线后，本体检才会全读校验")
        elif verify["status"] == "invalid_baseline":
            add("invalid_baseline", path="hash-baseline.json",
                detail=verify["error"] + "；基线不可用，静默损坏查不出，"
                       "请核对后显式 baseline record --yes 重建")
            notes.append("哈希基线已损坏，本轮未能校验静默损坏")
        else:
            for it in verify["groups"]["changed"]:
                add("content_changed", area="files", path=it["path"],
                    size=it["current_size"], baseline_size=it["baseline_size"],
                    size_changed=it["size_changed"], detail=it["detail"])
            for it in verify["groups"]["missing"]:
                add("content_missing", area="files", path=it["path"],
                    baseline_size=it["baseline_size"], detail=it["detail"])
            seen_unreadable = {i.get("path") for i in issues["unreadable"]}
            for it in verify["groups"]["unreadable"]:
                if it["path"] not in seen_unreadable:
                    add("unreadable", area="files", path=it["path"],
                        detail=it["detail"])
            notes.append("已按内容哈希基线全读校验（scrub）；changed 只报告，"
                         "不自动修复/不自动更新基线，合法修改也会报 changed")
            if verify["counts"]["new"]:
                notes.append(f"有 {verify['counts']['new']} 个文件是基线建立后"
                             "新增，未纳入基线（不算损坏，确认后显式重建纳入）")

        counts = {k: len(v) for k, v in issues.items()}
        issue_count = sum(counts.values())
        return {
            "ok": issue_count == 0,
            "status": "ok" if issue_count == 0 else "issues_found",
            "read_only": True,
            "checked_at": time.time(),
            "summary": {
                "file_count": len(root_files),
                "total_bytes": total_bytes,
                "quota_bytes": quota,
                "quota_used_percent": round(total_bytes * 100 / quota, 1)
                                      if quota else 0,
                "over_quota_bytes": over,
                "trash_bytes": trash_bytes,
                "versions_bytes": versions_bytes,
                "shares_checked": len(self.meta["shares"]),
                "favorites_checked": len(self.meta["favorites"]),
                "trash_checked": len(self.meta["trash"]),
                "version_files_checked": len(version_files),
                "issue_count": issue_count,
                "counts_by_type": counts,
                "hash_baseline": hash_baseline,
            },
            "issues": issues,
            "notes": notes,
        }

    def set_quota(self, quota_bytes):
        if quota_bytes < 0:
            raise ValueError("配额不能为负数（0 表示不限）")
        self.meta["quota_bytes"] = int(quota_bytes); self._save_meta()

    def upload(self, src, dest_dir="", overwrite=False, conflict=None):
        """conflict: error（默认拒绝）/ overwrite（覆盖留版本）/ rename（自动加 (1) 序号）。"""
        src = Path(src)
        if not src.is_file():
            raise FileNotFoundError(f"源文件不存在: {src}")
        if conflict is None:
            conflict = "overwrite" if overwrite else "error"
        if conflict not in ("error", "overwrite", "rename"):
            raise ValueError("conflict 只能是 error/overwrite/rename")
        dest_folder = self.resolve(dest_dir)
        dest_folder.mkdir(parents=True, exist_ok=True)
        dest = dest_folder / src.name
        if dest.exists() and conflict == "error":
            raise ValueError("同名文件已存在，如需覆盖请确认 overwrite")
        if dest.exists() and conflict == "rename":
            stem, suffix, n = src.stem, src.suffix, 1
            while dest.exists():
                dest = dest_folder / f"{stem} ({n}){suffix}"; n += 1
        quota = self.meta.get("quota_bytes", 0)
        if quota:
            new_total = self.stats()["total_bytes"] + src.stat().st_size
            if dest.exists():
                new_total -= dest.stat().st_size
            if new_total > quota:
                raise ValueError("超出配额上限，拒绝上传")
        if dest.exists():
            self._save_version(dest)  # 覆盖前旧版进 .versions
        shutil.copyfile(src, dest)
        self._log("上传", self._rel(dest))
        return self._rel(dest)

    def copy(self, rel, dest_dir, new_name=None):
        """复制文件/文件夹到网盘内另一目录（学 FileBrowser/Cloudreve copy）。"""
        src = self.resolve(rel)
        if not src.exists() or src == self.root.resolve():
            raise ValueError("要复制的对象不存在")
        if new_name and ("/" in new_name or "\\" in new_name or new_name in ("", ".", "..")):
            raise ValueError("新名称不合法")
        folder = self.resolve(dest_dir)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / (new_name or src.name)
        if dest.exists():
            raise ValueError("目标位置已有同名对象")
        if src.is_dir() and (dest == src or src in dest.resolve().parents):
            raise ValueError("不能把文件夹复制到它自己内部")
        size = src.stat().st_size if src.is_file() else \
            sum(p.stat().st_size for p in src.rglob("*") if p.is_file())
        quota = self.meta.get("quota_bytes", 0)
        if quota and self.stats()["total_bytes"] + size > quota:
            raise ValueError("超出配额上限，拒绝复制")
        if src.is_dir():
            shutil.copytree(src, dest)
        else:
            shutil.copyfile(src, dest)
        self._log("复制", f"{rel.strip('/')} -> {self._rel(dest)}")
        return self._rel(dest)

    def export_zip(self, rels, dest):
        """把文件/文件夹打包 ZIP 导出到网盘外（学批量打包下载）。rels 为路径或路径列表。"""
        if isinstance(rels, (str, Path)):
            rels = [str(rels)]
        if not rels:
            raise ValueError("没有要打包的对象")
        dest = Path(dest)
        if dest.suffix.lower() != ".zip":
            dest = dest.with_suffix(dest.suffix + ".zip") if dest.suffix else \
                dest.with_name(dest.name + ".zip")
        # 导出目标不能在网盘根内，避免把正在写的 zip 又打进去
        try:
            dest.resolve().relative_to(self.root.resolve())
            raise ValueError("ZIP 导出目标不能在网盘目录内")
        except ValueError as e:
            if "不能在网盘" in str(e):
                raise
        dest.parent.mkdir(parents=True, exist_ok=True)
        count = 0
        with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED) as z:
            for rel in rels:
                src = self.resolve(rel)
                if not src.exists():
                    raise FileNotFoundError(f"不存在: {rel}")
                if src.is_file():
                    z.write(src, arcname=src.name); count += 1
                else:
                    for p in sorted(src.rglob("*")):
                        if p.is_file():
                            z.write(p, arcname=str(Path(src.name) / p.relative_to(src)))
                            count += 1
        self._log("打包导出", f"{count} 个文件 -> {dest.name}")
        return {"dest": str(dest), "file_count": count, "size": dest.stat().st_size}

    def download(self, rel, dest):
        src = self.resolve(rel)
        if not src.is_file():
            raise FileNotFoundError(f"文件不存在: {rel}")
        dest = Path(dest)
        if dest.is_dir():
            dest = dest / src.name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        self._log("下载", rel.strip("/"))
        return str(dest)

    def rename(self, rel, new_name):
        if "/" in new_name or "\\" in new_name or new_name in ("", ".", ".."):
            raise ValueError("新名称不合法")
        src = self.resolve(rel)
        if not src.exists() or src == self.root.resolve():
            raise ValueError("要重命名的对象不存在")
        dest = src.parent / new_name
        if dest.exists():
            raise ValueError("同名对象已存在")
        old_rel = rel.strip("/")
        src.rename(dest)
        self._remap_paths(old_rel, self._rel(dest))
        self._log("重命名", f"{old_rel} -> {self._rel(dest)}")
        return self._rel(dest)

    def move(self, rel, dest_dir):
        src = self.resolve(rel)
        if not src.exists() or src == self.root.resolve():
            raise ValueError("要移动的对象不存在")
        folder = self.resolve(dest_dir)
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / src.name
        if dest.exists():
            raise ValueError("目标位置已有同名对象")
        if src.is_dir() and (dest == src or src in dest.parents):
            raise ValueError("不能把文件夹移入它自己内部")
        old_rel = rel.strip("/")
        shutil.move(str(src), str(dest))
        self._remap_paths(old_rel, self._rel(dest))
        self._log("移动", f"{old_rel} -> {self._rel(dest)}")
        return self._rel(dest)

    # ---------- 收藏 / 星标 ----------
    def set_starred(self, rel, starred=True):
        p = self.resolve(rel)
        if not p.exists() or p == self.root.resolve():
            raise ValueError("要收藏的对象不存在")
        key = rel.strip("/")
        if starred and key not in self.meta["favorites"]:
            self.meta["favorites"].append(key)
        elif not starred and key in self.meta["favorites"]:
            self.meta["favorites"].remove(key)
        self._log("收藏" if starred else "取消收藏", key)
        return key in self.meta["favorites"]

    def toggle_starred(self, rel):
        return self.set_starred(rel, rel.strip("/") not in self.meta["favorites"])

    def list_favorites(self):
        out = []
        for key in self.meta["favorites"]:
            try:
                p = self.resolve(key)
            except ValueError:
                continue
            out.append({"path": key, "name": p.name, "exists": p.exists(),
                        "is_dir": p.is_dir() if p.exists() else False,
                        "size": p.stat().st_size if p.is_file() else 0})
        return out

    def search(self, keyword="", category=None, ext=None, min_size=None, max_size=None):
        """文件名搜索 + 过滤（分类/扩展名/大小范围）。keyword 可空=只按过滤列。"""
        kw = (keyword or "").lower()
        ext = ("." + ext.lstrip(".").lower()) if ext else None
        out = []
        for p in sorted(self.root.rglob("*")):
            if kw and kw not in p.name.lower():
                continue
            size = p.stat().st_size if p.is_file() else 0
            if category and (not p.is_file() or category_of(p.name) != category):
                continue
            if ext and p.suffix.lower() != ext:
                continue
            if min_size is not None and size < min_size:
                continue
            if max_size is not None and size > max_size:
                continue
            out.append({"name": p.name, "path": self._rel(p), "is_dir": p.is_dir(),
                        "size": size, "category": category_of(p.name) if p.is_file() else "文件夹",
                        "starred": self._rel(p) in self.meta["favorites"]})
        return out

    def search_content(self, keyword, max_file_bytes=1024 * 1024, limit=100):
        """文本内容搜索：只查文本类扩展名、跳过超大文件，返回命中行片段。"""
        kw = keyword.lower()
        if not kw:
            raise ValueError("关键词不能为空")
        out = []
        for p in sorted(self.root.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in TEXT_EXTS:
                continue
            if p.stat().st_size > max_file_bytes:
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            for line in text.splitlines():
                if kw in line.lower():
                    out.append({"path": self._rel(p), "name": p.name,
                                "snippet": line.strip()[:200]})
                    break
            if len(out) >= limit:
                break
        return out

    # ---------- 回收站 ----------
    def delete(self, rel):
        src = self.resolve(rel)
        if not src.exists() or src == self.root.resolve():
            raise ValueError("要删除的对象不存在")
        tid = secrets.token_hex(6)
        stored = self.trash_dir / f"{tid}_{src.name}"
        shutil.move(str(src), str(stored))
        key = rel.strip("/")
        self.meta["trash"].append({"id": tid, "name": src.name, "original_path": key,
                                   "stored": stored.name, "deleted_at": time.time(),
                                   "is_dir": stored.is_dir()})
        self.meta["favorites"] = [p for p in self.meta["favorites"]
                                  if p != key and not p.startswith(key + "/")]
        self._log("删除到回收站", key)
        return tid

    def list_trash(self):
        return list(self.meta["trash"])

    def restore_trash(self, trash_id):
        for item in self.meta["trash"]:
            if item["id"] == trash_id:
                stored = self.trash_dir / item["stored"]
                if not stored.exists():
                    raise FileNotFoundError("回收站文件已丢失")
                dest = self.resolve(item["original_path"])
                if dest.exists():
                    raise ValueError("原位置已有同名对象，请先处理")
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(stored), str(dest))
                self.meta["trash"].remove(item)
                self._log("回收站恢复", item["original_path"])
                return item["original_path"]
        raise KeyError("回收站中找不到该项")

    def empty_trash(self, confirm=False):
        if not confirm:
            raise ValueError("清空回收站需要确认（confirm=True / CLI --yes）")
        n = len(self.meta["trash"])
        for item in self.meta["trash"]:
            p = self.trash_dir / item["stored"]
            if p.is_dir(): shutil.rmtree(p, ignore_errors=True)
            elif p.exists(): p.unlink()
        self.meta["trash"] = []
        self._log("清空回收站", f"{n} 项")
        return n

    def purge_trash(self, older_than_days=30, confirm=False, now=None):
        """保留策略：只彻底删除回收站里超过 N 天的项（学 Nextcloud 30 天保留），需确认。"""
        if not confirm:
            raise ValueError("清理过期回收站需要确认（confirm=True / CLI --yes）")
        if older_than_days < 0:
            raise ValueError("天数不能为负")
        now = time.time() if now is None else now
        cutoff = now - older_than_days * 86400
        keep, removed = [], 0
        for item in self.meta["trash"]:
            if item.get("deleted_at", now) <= cutoff:
                p = self.trash_dir / item["stored"]
                if p.is_dir(): shutil.rmtree(p, ignore_errors=True)
                elif p.exists(): p.unlink()
                removed += 1
            else:
                keep.append(item)
        self.meta["trash"] = keep
        self._log("清理过期回收站", f"{removed} 项（>{older_than_days} 天）")
        return removed

    @staticmethod
    def _retention_number(name, value, *, integer=False):
        if isinstance(value, bool) or not isinstance(value, (int, float)) \
                or not math.isfinite(value):
            raise ValueError(f"{name} 必须是有限数字")
        if integer and not isinstance(value, int):
            raise ValueError(f"{name} 必须是整数")
        return value

    @staticmethod
    def _stored_bytes(path):
        """回收站条目占用：普通文件大小 / 文件夹内普通文件总和；不跟随符号链接。"""
        if path.is_symlink():
            return 0
        if path.is_file():
            return path.stat().st_size
        if path.is_dir():
            return sum(p.stat().st_size for p in path.rglob("*")
                       if p.is_file() and not p.is_symlink())
        return 0

    def _versions_retention_preview(self, min_days, max_days, now):
        """版本区同口径（min 保护 / max 到期）只预览：本命令绝不删版本。

        年龄以版本文件 mtime 计（版本区没有 deleted_at 元数据）；
        容量上限是回收站口径，不套到版本区。分级稀疏保留走
        prune_versions_staggered（按版本文件名时间戳计龄），本预览不删。
        """
        groups = {"eligible": [], "protected_by_min": [], "kept": []}
        total = 0
        if self.versions_dir.is_dir():
            for p in sorted(self.versions_dir.rglob("*")):
                if p.is_symlink() or not p.is_file():
                    continue
                size = p.stat().st_size
                total += size
                age_days = (now - p.stat().st_mtime) / 86400
                if age_days < min_days:
                    kind, reason = "protected_by_min", "protected_by_min"
                elif max_days is not None and age_days >= max_days:
                    kind, reason = "eligible", "max_days_expired"
                else:
                    kind, reason = "kept", "within_retention"
                groups[kind].append({
                    "path": ".versions/" + str(
                        p.relative_to(self.versions_dir)).replace(os.sep, "/"),
                    "size_bytes": size, "age_days": round(age_days, 6),
                    "reason": reason})
        return {"preview_only": True, "total_bytes": total,
                "counts": {k: len(v) for k, v in groups.items()},
                "bytes": {k: sum(i["size_bytes"] for i in v)
                          for k, v in groups.items()},
                "groups": groups,
                "note": "版本区仅同口径预览（年龄按文件 mtime），本命令不删版本；"
                        "删旧版本走 prune-versions --keep N --yes，"
                        "或分级稀疏保留 prune-versions --staggered [--all] --yes"}

    def trash_retention(self, min_days=30, max_days=None, max_trash_bytes=None,
                        max_trash_percent=None, confirm=False, now=None):
        """回收站保留策略（retention obligation 本地版，学 Nextcloud Deleted Files）。

        语义：年龄 < min_days 永不删（最小保留期保护，哪怕超容量）；
        年龄 >= max_days（若设）到期可删；回收站总占用超容量上限时，
        从最旧开始删已过 min 的条目直至达标（先算 max 到期释放的空间）。
        容量上限二选一：max_trash_bytes 直接给字节；max_trash_percent 是
        「剩余配额」的百分比（剩余配额 = 配额 - files 区占用，回收站/版本
        不计入配额，与 stats/integrity 口径一致），未设配额时无法计算、
        明示报错，绝不编造分母。
        默认只预览不删（不写 meta、不记日志）；confirm=True 才真删，
        且只删本次判定 eligible 的条目。记录损坏（deleted_at 不合法 /
        stored 不合法或文件丢失 / 多条记录共用同一 stored）一律 kept
        不删；.trash 里无记录的孤儿文件计入总占用但不删（integrity 报告）。
        版本区只做同口径预览，绝不随本命令删除。
        """
        # ---- 参数校验：任何非法参数都在读/删之前报错，不落盘不删 ----
        min_days = self._retention_number("min_days", min_days)
        if min_days < 0:
            raise ValueError("min_days 不能为负")
        if max_days is not None:
            max_days = self._retention_number("max_days", max_days)
            if max_days < 0:
                raise ValueError("max_days 不能为负")
            if max_days < min_days:
                raise ValueError(
                    f"max_days（{max_days}）不能小于 min_days（{min_days}）："
                    "最小保留期内的条目永不删，到期上限更小没有意义")
        if max_trash_bytes is not None and max_trash_percent is not None:
            raise ValueError("max_trash_bytes 与 max_trash_percent 只能选一个")
        if max_trash_bytes is not None:
            max_trash_bytes = self._retention_number(
                "max_trash_bytes", max_trash_bytes, integer=True)
            if max_trash_bytes < 0:
                raise ValueError("max_trash_bytes 不能为负")
        if max_trash_percent is not None:
            max_trash_percent = self._retention_number(
                "max_trash_percent", max_trash_percent)
            if not 0 <= max_trash_percent <= 100:
                raise ValueError("max_trash_percent 必须在 0~100 之间")
        now = time.time() if now is None else self._retention_number("now", now)

        # ---- 容量上限口径 ----
        cap_bytes, cap_source = None, None
        quota_bytes = self.meta.get("quota_bytes", 0)
        files_bytes = remaining_quota_bytes = None
        if max_trash_bytes is not None:
            cap_bytes, cap_source = int(max_trash_bytes), "max_trash_bytes"
        elif max_trash_percent is not None:
            if isinstance(quota_bytes, bool) \
                    or not isinstance(quota_bytes, (int, float)) \
                    or not math.isfinite(quota_bytes) or quota_bytes <= 0:
                raise ValueError(
                    "未设置配额（quota_bytes 为 0/不限），无法计算 "
                    "max_trash_percent 的分母（剩余配额 = 配额 - files 区占用）；"
                    "请先用 quota 设置配额，或改用 max_trash_bytes 直接给字节上限")
            quota_bytes = int(quota_bytes)
            files_bytes = self.stats()["total_bytes"]
            remaining_quota_bytes = max(0, quota_bytes - files_bytes)
            cap_bytes = int(remaining_quota_bytes * max_trash_percent / 100)
            cap_source = "max_trash_percent_of_remaining_quota"

        # ---- 逐条判定（先 min 保护 / 记录损坏，再 max 到期，最后容量）----
        stored_counts = {}
        for item in self.meta["trash"]:
            if isinstance(item, dict) and isinstance(item.get("stored"), str):
                stored_counts[item["stored"]] = \
                    stored_counts.get(item["stored"], 0) + 1
        entries, referenced = [], set()
        for item in self.meta["trash"]:
            entry = {"id": None, "name": None, "original_path": None,
                     "stored": None, "deleted_at": None, "age_days": None,
                     "size_bytes": 0, "is_dir": False, "exists": False,
                     "reason": None, "detail": "", "_item": item}
            entries.append(entry)
            if not isinstance(item, dict):
                entry.update(reason="invalid_record",
                             detail="回收站记录不是对象，不删（integrity 报告）")
                continue
            entry.update(id=item.get("id"), name=item.get("name"),
                         original_path=item.get("original_path"),
                         stored=item.get("stored"),
                         deleted_at=item.get("deleted_at"))
            stored = item.get("stored")
            if not isinstance(stored, str) or not stored \
                    or "/" in stored or "\\" in stored \
                    or stored in (".", ".."):
                entry.update(reason="invalid_stored",
                             detail="stored 不是 .trash 内的单个文件名，不删")
                continue
            referenced.add(stored)
            path = self.trash_dir / stored
            entry["exists"] = path.exists() or path.is_symlink()
            entry["is_dir"] = path.is_dir() and not path.is_symlink()
            entry["size_bytes"] = self._stored_bytes(path) if entry["exists"] else 0
            deleted_at = item.get("deleted_at")
            if isinstance(deleted_at, bool) \
                    or not isinstance(deleted_at, (int, float)) \
                    or not math.isfinite(deleted_at):
                entry.update(reason="invalid_deleted_at",
                             detail="deleted_at 缺失/不合法，算不出年龄，不删")
                continue
            entry["age_days"] = round((now - deleted_at) / 86400, 6)
            if stored_counts.get(stored, 0) > 1:
                entry.update(reason="duplicate_stored_reference",
                             detail="多条记录共用同一 stored 文件，删一条会悬空"
                                    "另一条，不删")
            elif not entry["exists"]:
                entry.update(reason="missing_stored_file",
                             detail="回收站文件已丢失，记录保留待人工处理"
                                    "（integrity 报告），本命令不删记录")
            elif entry["age_days"] < min_days:
                entry.update(reason="protected_by_min",
                             detail=f"年龄 {entry['age_days']} 天 < 最小保留期 "
                                    f"{min_days} 天，永不删（哪怕超容量）")
            elif max_days is not None and entry["age_days"] >= max_days:
                entry.update(reason="max_days_expired",
                             detail=f"年龄 {entry['age_days']} 天 >= 到期上限 "
                                    f"{max_days} 天")
            else:
                entry.update(reason="within_retention",
                             detail="已过最小保留期、未到期、容量未要求清理")

        # 孤儿文件（.trash 里无记录指向）：计入总占用，不删
        orphan_bytes = orphan_count = 0
        if self.trash_dir.is_dir():
            for p in self.trash_dir.iterdir():
                if p.name not in referenced:
                    orphan_count += 1
                    orphan_bytes += self._stored_bytes(p)
        entries_bytes = sum(e["size_bytes"] for e in entries)
        total_bytes = entries_bytes + orphan_bytes

        eligible = [e for e in entries if e["reason"] == "max_days_expired"]
        # ---- 容量：超上限时从最旧开始补删已过 min 的条目，直至达标 ----
        if cap_bytes is not None:
            projected = total_bytes - sum(e["size_bytes"] for e in eligible)
            candidates = sorted(
                (e for e in entries if e["reason"] == "within_retention"),
                key=lambda e: e["deleted_at"])
            for e in candidates:
                if projected <= cap_bytes:
                    break
                e.update(reason="capacity_oldest_first",
                         detail=f"回收站占用超上限 {cap_bytes} 字节，"
                                "从最旧开始清理（已过最小保留期）")
                eligible.append(e)
                projected -= e["size_bytes"]

        eligible.sort(key=lambda e: e["deleted_at"])
        protected = [e for e in entries if e["reason"] == "protected_by_min"]
        eligible_ids = {id(e) for e in eligible}
        protected_ids = {id(e) for e in protected}
        kept = [e for e in entries
                if id(e) not in eligible_ids and id(e) not in protected_ids]
        freed = sum(e["size_bytes"] for e in eligible)
        projected_bytes = total_bytes - freed

        # ---- 真删：只删 eligible，失败的保留记录并明示 ----
        deleted, errors = [], []
        if confirm:
            for e in eligible:
                path = self.trash_dir / e["stored"]
                try:
                    if path.is_symlink() or path.is_file():
                        path.unlink()
                    elif path.is_dir():
                        shutil.rmtree(path)
                    else:
                        raise FileNotFoundError(f".trash/{e['stored']} 已不存在")
                except OSError as exc:
                    errors.append({"id": e["id"], "stored": e["stored"],
                                   "detail": f"删除失败，记录保留: {exc}"})
                else:
                    deleted.append(e)
            if deleted:
                gone = {id(e["_item"]) for e in deleted}
                self.meta["trash"] = [it for it in self.meta["trash"]
                                      if id(it) not in gone]
                self._log("回收站保留策略清理",
                          f"删 {len(deleted)} 项，释放 "
                          f"{sum(e['size_bytes'] for e in deleted)} 字节"
                          f"（min {min_days} 天"
                          + (f"，max {max_days} 天" if max_days is not None else "")
                          + (f"，上限 {cap_bytes} 字节" if cap_bytes is not None else "")
                          + "）")

        def public(group):
            return [{k: v for k, v in e.items() if k != "_item"} for e in group]

        notes = ["默认只预览不删；confirm/--yes 才真删，且只删 eligible",
                 f"年龄 < min_days（{min_days} 天）的条目永不删，"
                 "哪怕回收站超容量上限"]
        if max_days is None and cap_bytes is None:
            notes.append("未设 max_days 也未设容量上限：没有任何删除触发条件，"
                         "eligible 必为空（相当于 Nextcloud 的 disabled）")
        if cap_source == "max_trash_percent_of_remaining_quota":
            notes.append(
                f"max_trash_percent 分母为剩余配额：配额 {quota_bytes} - "
                f"files 区占用 {files_bytes} = {remaining_quota_bytes} 字节，"
                f"上限 = 其 {max_trash_percent}% 向下取整 = {cap_bytes} 字节"
                "（回收站/版本不计入配额，与 stats 口径一致）")
        if orphan_count:
            notes.append(f".trash 里有 {orphan_count} 个无记录孤儿文件"
                         f"（{orphan_bytes} 字节）：计入总占用但本命令不删，"
                         "见 integrity 报告")
        if cap_bytes is not None and projected_bytes > cap_bytes:
            notes.append(
                f"删完 eligible 后预计仍超上限 {projected_bytes - cap_bytes} 字节："
                f"被最小保留期保护 {len(protected)} 项/"
                f"{sum(e['size_bytes'] for e in protected)} 字节不可删"
                + (f"，另有孤儿 {orphan_bytes} 字节不删" if orphan_bytes else "")
                + "，只能等保护期过或调大上限")
        return {
            "dry_run": not confirm, "applied": bool(confirm),
            "policy": {"min_days": min_days, "max_days": max_days,
                       "max_trash_bytes": max_trash_bytes,
                       "max_trash_percent": max_trash_percent,
                       "cap_bytes": cap_bytes, "cap_source": cap_source,
                       "quota_bytes": (quota_bytes if cap_source ==
                                       "max_trash_percent_of_remaining_quota"
                                       else None),
                       "files_bytes": files_bytes,
                       "remaining_quota_bytes": remaining_quota_bytes},
            "summary": {
                "total_trash_bytes": total_bytes,
                "entries_bytes": entries_bytes,
                "orphan_count": orphan_count, "orphan_bytes": orphan_bytes,
                "eligible_count": len(eligible), "eligible_bytes": freed,
                "protected_by_min_count": len(protected),
                "protected_by_min_bytes": sum(e["size_bytes"] for e in protected),
                "kept_count": len(kept),
                "kept_bytes": sum(e["size_bytes"] for e in kept),
                "projected_trash_bytes": projected_bytes,
                "cap_bytes": cap_bytes,
                "over_cap_before_bytes": (max(0, total_bytes - cap_bytes)
                                          if cap_bytes is not None else None),
                "over_cap_after_bytes": (max(0, projected_bytes - cap_bytes)
                                         if cap_bytes is not None else None),
                "deleted_count": len(deleted),
                "deleted_bytes": sum(e["size_bytes"] for e in deleted),
                "actual_trash_bytes_after": (
                    total_bytes - sum(e["size_bytes"] for e in deleted)
                    if confirm else None),
            },
            "groups": {"eligible": public(eligible),
                       "protected_by_min": public(protected),
                       "kept": public(kept)},
            "errors": errors,
            "versions_preview": self._versions_retention_preview(
                min_days, max_days, now),
            "notes": notes,
        }

    # ---------- 版本 ----------
    def _save_version(self, path):
        rel = self._rel(path)
        folder = self.versions_dir / rel
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d%H%M%S") + f"_{int(time.time()*1000)%1000:03d}"
        shutil.copyfile(path, folder / f"{stamp}_{path.name}")

    def list_versions(self, rel):
        folder = self.versions_dir / self._rel(self.resolve(rel))
        if not folder.is_dir():
            return []
        return [{"name": p.name, "size": p.stat().st_size, "modified_at": p.stat().st_mtime}
                for p in sorted(folder.iterdir()) if p.is_file()]

    def restore_version(self, rel, version_name):
        if "/" in version_name or "\\" in version_name:
            raise ValueError("版本名称不合法")
        src = self.versions_dir / self._rel(self.resolve(rel)) / version_name
        if not src.is_file():
            raise FileNotFoundError("版本不存在")
        dest = self.resolve(rel)
        if dest.exists():
            self._save_version(dest)  # 恢复前先把当前版也留档
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        self._log("恢复版本", rel.strip("/"))
        return rel

    def prune_versions(self, rel, keep=5, confirm=False):
        """版本保留上限：只留最新 keep 份，删更旧的（学 Syncthing simple 保留 N 份），需确认。"""
        if not confirm:
            raise ValueError("清理旧版本需要确认（confirm=True / CLI --yes）")
        if keep < 0:
            raise ValueError("keep 不能为负")
        folder = self.versions_dir / self._rel(self.resolve(rel))
        if not folder.is_dir():
            return 0
        files = sorted([p for p in folder.iterdir() if p.is_file()],
                       key=lambda p: p.stat().st_mtime)
        old = files[:-keep] if keep else files
        for p in old:
            p.unlink()
        if old:
            self._log("清理旧版本", f"{rel.strip('/')} 删 {len(old)} 份，留 {keep} 份")
        return len(old)

    @staticmethod
    def _parse_version_timestamp(name, owner_name):
        """解析版本文件名时间戳；格式不对/日期不合法/后缀与主文件不符返回 None。"""
        m = _VERSION_NAME_RE.match(name)
        if not m or m.group(3) != owner_name:
            return None
        try:
            dt = datetime.strptime(m.group(1), "%Y%m%d%H%M%S")
        except ValueError:
            return None
        return time.mktime(dt.timetuple()) + int(m.group(2)) / 1000

    @staticmethod
    def _staggered_band(age_seconds):
        for idx, (low, high, window, label) in enumerate(STAGGERED_BANDS):
            if low <= age_seconds and (high is None or age_seconds < high):
                return idx, window, label
        return len(STAGGERED_BANDS) - 1, STAGGERED_BANDS[-1][2], \
            STAGGERED_BANDS[-1][3]

    def _version_chain_entries(self, folder, owner_rel, descend_subdirs):
        """列一条版本链的直接条目（不跟随符号链接）。

        descend_subdirs=True（全库模式）时子目录是别的版本链，不计入本链；
        False（单文件模式）时子目录计为本链的非法条目、保留不删。
        """
        entries = []
        if not folder.is_dir() or folder.is_symlink():
            return entries
        for p in sorted(folder.iterdir(), key=lambda x: x.name):
            if p.is_dir() and not p.is_symlink():
                if not descend_subdirs:
                    entries.append({"name": p.name, "path_obj": p,
                                    "kind": "subdir"})
                continue
            entries.append({"name": p.name, "path_obj": p, "kind": "entry"})
        return entries

    def _discover_version_chains(self):
        """全库扫描 .versions：返回 (chains, loose_entries, empty_dir_count)。

        chains: [(owner_rel, folder)]，含直接条目的目录即一条版本链
        （主文件已不存在的孤儿链也纳入，报告里标 owner_exists=False）。
        loose_entries: .versions 根目录散落文件/符号链接目录，不属于任何链。
        不跟随符号链接目录（防逃逸 .versions）。
        """
        chains, loose, empty_dirs = [], [], 0
        if not self.versions_dir.is_dir():
            return chains, loose, empty_dirs
        stack = [(self.versions_dir, "")]
        while stack:
            folder, rel = stack.pop()
            children = sorted(folder.iterdir(), key=lambda x: x.name)
            has_direct = False
            for p in children:
                if p.is_dir() and not p.is_symlink():
                    stack.append((p, f"{rel}/{p.name}" if rel else p.name))
                elif rel:
                    has_direct = True
                else:
                    loose.append(p)
            if rel and has_direct:
                chains.append((rel, folder))
            elif rel and not children:
                empty_dirs += 1
        chains.sort(key=lambda c: c[0])
        return chains, loose, empty_dirs

    def prune_versions_staggered(self, rel=None, all_files=False,
                                 max_age_days=None, min_keep_days=0,
                                 confirm=False, now=None):
        """版本分级稀疏保留（学 Nextcloud versions 稀疏化，只学语义自写）。

        每文件版本链独立套用 STAGGERED_BANDS：按版本年龄分档、窗口按
        时间戳对齐、每窗口留最新一份（与 Syncthing staggered 留最旧
        口径相反，报告明示）。版本时间以文件名时间戳为准（本地时间）；
        解析不了/后缀与主文件不符/符号链接/非普通文件一律不删并计数。
        保护优先于删除：未来时间戳不删；年龄 < min_keep_days 全留；
        每文件最新 2 份保底永不删（哪怕超 max_age_days，绝不删光）。
        max_age_days 给定时年龄严格大于它（>，等于不算超龄）且未受
        保护的版本可删；不给 = 不设超龄上限（只稀疏化，相当于永久
        保留稀疏后的版本；注意与 Syncthing maxAge=0 表示永久不同，
        这里 max_age_days=0 表示除保底/保护外全删）。
        默认只预览不删、不写 meta、不记日志；confirm=True 才真删，
        且只删本次判定 eligible 的 .versions 内普通文件。
        rel（单文件，经 resolve 防路径穿越）与 all_files（全库）
        必须二选一。手动命令，不自动定时删。
        """
        # ---- 参数校验：非法参数在读/删之前报错，不删任何东西 ----
        if all_files and rel:
            raise ValueError("rel 与 all_files 只能选一个（单文件或全库）")
        if not all_files and not (isinstance(rel, str) and rel.strip("/")):
            raise ValueError("请给单文件路径 rel，或用 all_files=True 全库扫描")
        min_keep_days = self._retention_number("min_keep_days", min_keep_days)
        if min_keep_days < 0:
            raise ValueError("min_keep_days 不能为负")
        if max_age_days is not None:
            max_age_days = self._retention_number("max_age_days", max_age_days)
            if max_age_days < 0:
                raise ValueError("max_age_days 不能为负")
            if max_age_days < min_keep_days:
                raise ValueError(
                    f"max_age_days（{max_age_days}）不能小于 min_keep_days"
                    f"（{min_keep_days}）：最小保留期内的版本永不删，"
                    "超龄上限更小没有意义")
        now = time.time() if now is None else self._retention_number("now", now)
        min_keep_latest = 2

        # ---- 确定版本链 ----
        loose_paths, empty_dir_count = [], 0
        if all_files:
            chain_specs, loose_paths, empty_dir_count = \
                self._discover_version_chains()
        else:
            owner_rel = self._rel(self.resolve(rel))  # resolve 防路径穿越
            chain_specs = [(owner_rel, self.versions_dir / owner_rel)]

        versions_root = self.versions_dir.resolve()
        files, errors = [], []
        for owner_rel, folder in chain_specs:
            owner_name = owner_rel.rsplit("/", 1)[-1]
            try:
                owner_exists = self.resolve(owner_rel).is_file()
            except ValueError:
                owner_exists = False
            raw = self._version_chain_entries(folder, owner_rel,
                                              descend_subdirs=all_files)
            if not all_files and folder.exists() \
                    and (folder.is_symlink() or not folder.is_dir()):
                # .versions/<rel> 本身是散落文件/链接而非版本目录：计非法不删
                raw = [{"name": folder.name, "path_obj": folder,
                        "kind": "entry"}]
            entries = []
            for item in raw:
                p = item["path_obj"]
                shown = ".versions/" + str(
                    p.relative_to(self.versions_dir)).replace(os.sep, "/") \
                    if p != folder else f".versions/{owner_rel}"
                entry = {"name": item["name"], "path": shown,
                         "size_bytes": 0, "timestamp": None,
                         "age_seconds": None, "age_days": None,
                         "band": None, "window_seconds": None,
                         "decision": "keep", "reason": None, "detail": "",
                         "deleted": False, "_path_obj": p}
                entries.append(entry)
                if item["kind"] == "subdir":
                    entry.update(reason="invalid_entry",
                                 detail="版本目录里的子目录，不是版本文件，不删")
                    continue
                if p.is_symlink() or not p.is_file():
                    entry.update(reason="invalid_entry",
                                 detail="符号链接/非普通文件，不跟随、不删")
                    continue
                entry["size_bytes"] = p.stat().st_size
                ts = self._parse_version_timestamp(item["name"], owner_name)
                if ts is None:
                    entry.update(
                        reason="invalid_name",
                        detail="文件名不符合 <时间戳>_<毫秒>_"
                               f"{owner_name} 格式，解析不了版本时间，不删")
                    continue
                entry["timestamp"] = ts
                entry["age_seconds"] = round(now - ts, 3)
                entry["age_days"] = round((now - ts) / 86400, 6)
                if ts > now:
                    entry.update(reason="future_timestamp",
                                 detail="版本时间戳在未来（时钟/拷贝异常），不删")
            # ---- 稀疏判定：保护优先，其次超龄，最后窗口去重 ----
            valid = sorted(
                (e for e in entries if e["timestamp"] is not None
                 and e["reason"] is None),
                key=lambda e: (e["timestamp"], e["name"]), reverse=True)
            for rank, e in enumerate(valid):
                idx, window, label = self._staggered_band(e["age_seconds"])
                e["band"], e["window_seconds"] = label, window
                if e["age_seconds"] < min_keep_days * 86400:
                    e.update(reason="protected_min_keep_days",
                             detail=f"年龄 {e['age_days']} 天 < 最小保留期 "
                                    f"{min_keep_days} 天，全留")
                elif rank < min_keep_latest:
                    e.update(reason="protected_latest_floor",
                             detail=f"每文件最新 {min_keep_latest} 份保底，"
                                    "永不删（绝不删光）")
            representatives = {}
            for e in valid:  # 已按时间戳从新到旧
                if e["reason"] in ("protected_min_keep_days",
                                   "protected_latest_floor"):
                    # 受保护的版本占住所在窗口的代表位，同窗口更旧的可删
                    key = (e["window_seconds"],
                           int(e["timestamp"] // e["window_seconds"]))
                    representatives.setdefault(key, e["name"])
                    continue
                if max_age_days is not None \
                        and e["age_seconds"] > max_age_days * 86400:
                    e.update(decision="delete", reason="max_age_expired",
                             detail=f"年龄 {e['age_days']} 天 > 超龄上限 "
                                    f"{max_age_days} 天")
                    continue
                key = (e["window_seconds"],
                       int(e["timestamp"] // e["window_seconds"]))
                if key in representatives:
                    e.update(
                        decision="delete", reason="staggered_duplicate",
                        detail=f"{e['band']}：同窗口已有更新版本 "
                               f"{representatives[key]}，本份稀疏掉")
                else:
                    representatives[key] = e["name"]
                    e.update(reason="window_representative",
                             detail=f"{e['band']}：本窗口最新一份，保留")
            entries.sort(key=lambda e: (e["timestamp"] is None,
                                        -(e["timestamp"] or 0), e["name"]))
            eligible = [e for e in entries if e["decision"] == "delete"]
            files.append({
                "path": owner_rel, "owner_exists": owner_exists,
                "version_count": len(entries),
                "total_bytes": sum(e["size_bytes"] for e in entries),
                "eligible_count": len(eligible),
                "eligible_bytes": sum(e["size_bytes"] for e in eligible),
                "kept_count": len(entries) - len(eligible),
                "kept_bytes": sum(e["size_bytes"] for e in entries
                                  if e["decision"] == "keep"),
                "invalid_count": sum(1 for e in entries if e["reason"] in
                                     ("invalid_name", "invalid_entry")),
                "future_count": sum(1 for e in entries
                                    if e["reason"] == "future_timestamp"),
                "entries": entries})

        loose_entries = []
        for p in loose_paths:
            size = p.stat().st_size if p.is_file() and not p.is_symlink() else 0
            loose_entries.append({
                "name": p.name, "path": f".versions/{p.name}",
                "size_bytes": size, "decision": "keep",
                "reason": "loose_file",
                "detail": ".versions 根目录散落文件，不属于任何版本链，"
                          "不删（见 integrity 报告）"})

        # ---- 真删：只删 eligible，删除前复核仍在 .versions 内 ----
        deleted_count = deleted_bytes = 0
        if confirm:
            for f in files:
                for e in f["entries"]:
                    if e["decision"] != "delete":
                        continue
                    p = e["_path_obj"]
                    try:
                        resolved_parent = p.parent.resolve()
                        if p.is_symlink() or not p.is_file() \
                                or resolved_parent != versions_root \
                                and versions_root not in resolved_parent.parents:
                            raise ValueError("删除前复核未通过（不在 .versions "
                                             "内的普通文件），跳过不删")
                        p.unlink()
                    except (OSError, ValueError) as exc:
                        errors.append({"path": e["path"],
                                       "detail": f"删除失败，文件保留: {exc}"})
                    else:
                        e["deleted"] = True
                        deleted_count += 1
                        deleted_bytes += e["size_bytes"]
            if deleted_count:
                scope = "全库" if all_files else chain_specs[0][0]
                self._log("版本稀疏保留清理",
                          f"{scope} 删 {deleted_count} 份，释放 "
                          f"{deleted_bytes} 字节（min-keep {min_keep_days} 天"
                          + (f"，max-age {max_age_days} 天"
                             if max_age_days is not None else "") + "）")

        def public_file(f):
            return {**{k: v for k, v in f.items() if k != "entries"},
                    "entries": [{k: v for k, v in e.items()
                                 if k != "_path_obj"}
                                for e in f["entries"]]}

        total_bytes = sum(f["total_bytes"] for f in files) \
            + sum(e["size_bytes"] for e in loose_entries)
        eligible_bytes = sum(f["eligible_bytes"] for f in files)
        notes = ["默认只预览不删；confirm/--yes 才真删，且只删 eligible",
                 "窗口口径：每窗口留最新一份（Nextcloud 式）；"
                 "Syncthing staggered 是每区间留最旧一份，本项目不采用",
                 f"每文件最新 {min_keep_latest} 份保底永不删，"
                 "未来时间戳与解析不了文件名的版本不删",
                 "手动命令，不自动定时清理；容量上限仍只套回收站，"
                 "不套版本区"]
        if max_age_days is None:
            notes.append("未设 max_age_days：只做稀疏化，不因超龄删除"
                         "（稀疏后的版本永久保留）")
        orphan_chains = [f["path"] for f in files if not f["owner_exists"]]
        if orphan_chains:
            notes.append(f"{len(orphan_chains)} 条版本链的主文件已不存在"
                         "（孤儿版本，可能是有意保留的历史）：仍按同一"
                         "规则预览/清理，执行前请确认")
        if loose_entries:
            notes.append(f".versions 根目录有 {len(loose_entries)} 个散落"
                         "文件：不属于任何版本链，不删")
        return {
            "dry_run": not confirm, "applied": bool(confirm),
            "policy": {"mode": "staggered", "all_files": bool(all_files),
                       "path": None if all_files else chain_specs[0][0],
                       "max_age_days": max_age_days,
                       "min_keep_days": min_keep_days,
                       "min_keep_latest": min_keep_latest,
                       "window_keep": "newest",
                       "bands": [{"min_age_seconds": low,
                                  "max_age_seconds": high,
                                  "window_seconds": window, "label": label}
                                 for low, high, window, label
                                 in STAGGERED_BANDS]},
            "summary": {
                "file_count": len(files),
                "version_count": sum(f["version_count"] for f in files),
                "total_bytes": total_bytes,
                "eligible_count": sum(f["eligible_count"] for f in files),
                "eligible_bytes": eligible_bytes,
                "kept_count": sum(f["kept_count"] for f in files),
                "invalid_count": sum(f["invalid_count"] for f in files),
                "future_count": sum(f["future_count"] for f in files),
                "loose_count": len(loose_entries),
                "loose_bytes": sum(e["size_bytes"] for e in loose_entries),
                "empty_dir_count": empty_dir_count,
                "projected_bytes": total_bytes - eligible_bytes,
                "deleted_count": deleted_count,
                "deleted_bytes": deleted_bytes,
                "actual_bytes_after": (total_bytes - deleted_bytes
                                       if confirm else None)},
            "files": [public_file(f) for f in files],
            "loose_entries": loose_entries,
            "errors": errors,
            "notes": notes}

    # ---------- 分享 ----------
    @staticmethod
    def _public_share(s):
        out = {k: v for k, v in s.items() if k not in ("password_hash", "password_salt")}
        out["has_password"] = bool(s.get("password_hash"))
        out.setdefault("max_downloads", 0)
        return out

    def create_share(self, rel, expires_hours=24, password=None, max_downloads=0):
        """分享：可选提取码（只存加盐 PBKDF2 哈希，不存明文）+ 下载次数上限（0=不限）。"""
        target = self.resolve(rel)
        if not target.is_file():
            raise ValueError("只能分享文件")
        if max_downloads < 0:
            raise ValueError("下载次数上限不能为负（0 表示不限）")
        share = {"token": secrets.token_urlsafe(18), "path": rel.strip("/"),
                 "permission": "只读", "created_at": time.time(),
                 "expires_at": time.time() + expires_hours * 3600 if expires_hours else 0,
                 "access_count": 0, "max_downloads": int(max_downloads)}
        if password:
            salt = secrets.token_hex(16)
            share["password_salt"] = salt
            share["password_hash"] = hashlib.pbkdf2_hmac(
                "sha256", str(password).encode("utf-8"),
                bytes.fromhex(salt), 60_000).hex()
        self.meta["shares"].append(share)
        self._log("创建分享", rel.strip("/"))
        return self._public_share(share)

    def list_shares(self):
        return [self._public_share(s) for s in self.meta["shares"]]

    def revoke_share(self, token):
        before = len(self.meta["shares"])
        self.meta["shares"] = [s for s in self.meta["shares"] if s["token"] != token]
        if len(self.meta["shares"]) == before:
            raise KeyError("找不到该分享")
        self._log("撤销分享", token[:6] + "…")

    def resolve_share(self, token, now=None, password=None, count=True):
        now = time.time() if now is None else now
        for s in self.meta["shares"]:
            if secrets.compare_digest(s["token"], token):
                if s.get("expires_at") and now > s["expires_at"]:
                    raise ValueError("分享链接已过期")
                if s.get("password_hash"):
                    if not password:
                        raise ValueError("该分享需要提取码（?code=提取码）")
                    digest = hashlib.pbkdf2_hmac(
                        "sha256", str(password).encode("utf-8"),
                        bytes.fromhex(s["password_salt"]), 60_000).hex()
                    if not secrets.compare_digest(digest, s["password_hash"]):
                        raise ValueError("提取码不正确")
                max_dl = s.get("max_downloads", 0)
                if max_dl and s.get("access_count", 0) >= max_dl:
                    raise ValueError("分享下载次数已达上限")
                path = self.resolve(s["path"])
                if not path.is_file():
                    raise FileNotFoundError("分享的文件已不存在")
                if count:
                    s["access_count"] = s.get("access_count", 0) + 1
                    self._log("分享下载", s["path"])
                return path
        raise KeyError("分享链接无效")

    # ---------- 局域网 HTTP（默认关，只读） ----------
    SERVER_WARNING = "警告：HTTP 服务开启后，局域网内任何人都能浏览和下载网盘文件（只读，无密码）。请只在可信局域网临时开启，用完关闭。"

    def start_server(self, host="0.0.0.0", port=0):
        if self._server:
            raise ValueError("HTTP 服务已在运行")
        drive = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _send_file(self, path, preview=False, head_only=False):
                """流式发送 + Range 分段（大文件/媒体拖动），不整文件读进内存。"""
                path = Path(path)
                size = path.stat().st_size
                start, end, status = 0, size - 1, 200
                range_hdr = self.headers.get("Range", "")
                if range_hdr.startswith("bytes=") and size:
                    spec = range_hdr[6:].split(",")[0].strip()
                    try:
                        a, _, b = spec.partition("-")
                        if a == "":  # 后缀范围 bytes=-N
                            start = max(0, size - int(b))
                        else:
                            start = int(a)
                            end = min(size - 1, int(b)) if b else size - 1
                        if start > end or start >= size:
                            raise ValueError
                        status = 206
                    except ValueError:
                        self.send_response(416)
                        self.send_header("Content-Range", f"bytes */{size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers(); return
                length = max(0, end - start + 1) if size else 0
                inline = preview and path.suffix.lower() in PREVIEW_EXTS
                self.send_response(status)
                self.send_header("Content-Type",
                                 mimetypes.guess_type(str(path))[0] or "application/octet-stream")
                self.send_header("Content-Disposition",
                                 f"{'inline' if inline else 'attachment'}; "
                                 f"filename*=UTF-8''{urllib.parse.quote(path.name)}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("X-Content-Type-Options", "nosniff")
                if status == 206:
                    self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                if head_only or not length:
                    return
                with open(path, "rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(1024 * 64, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)

            def _send_html(self, body, code=200):
                data = body.encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(data)

            def do_HEAD(self):
                self.do_GET(head_only=True)

            def do_GET(self, head_only=False):
                parsed = urllib.parse.urlparse(self.path)
                path = urllib.parse.unquote(parsed.path)
                query = urllib.parse.parse_qs(parsed.query)
                preview = query.get("preview", ["0"])[0] in ("1", "true")
                try:
                    if path.startswith("/s/"):
                        code = query.get("code", [None])[0]
                        return self._send_file(
                            drive.resolve_share(path[3:], password=code, count=not head_only),
                            preview=preview, head_only=head_only)
                    if path.startswith("/f/"):
                        target = drive.resolve(path[3:])
                        if not target.is_file():
                            return self._send_html("<h1>404 文件不存在</h1>", 404)
                        return self._send_file(target, preview=preview,
                                               head_only=head_only)
                    rel = path.strip("/")
                    items = drive.list_dir(rel)
                    rows = "".join(
                        f'<li><a href="{"/" + urllib.parse.quote(i["path"]) + "/" if i["is_dir"] else "/f/" + urllib.parse.quote(i["path"])}">'
                        f'{html.escape(i["name"])}{"/" if i["is_dir"] else ""}</a> '
                        f'({i["size"]} 字节)</li>' for i in items)
                    self._send_html(f"<h1>小狗网盘（只读）</h1><ul>{rows}</ul>")
                except (ValueError, KeyError, FileNotFoundError) as e:
                    self._send_html(f"<h1>无法访问</h1><p>{html.escape(str(e))}</p>", 403)

        self._server = ThreadingHTTPServer((host, port), Handler)
        self._server_thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._server_thread.start()
        return self._server.server_address[1]

    def stop_server(self):
        if self._server:
            self._server.shutdown(); self._server.server_close()
            self._server = None; self._server_thread = None
            return True
        return False

    @property
    def server_running(self):
        return self._server is not None
