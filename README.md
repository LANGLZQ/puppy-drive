# 小狗网盘 puppy-drive v1.0.0

本地优先的网盘管理工具：无广告、无会员、无弹窗，纯标准库 + tkinter，中文界面。

## 功能
- 本地文件管理：根目录内浏览/新建文件夹/上传（复制入）/下载（复制出）/重命名/移动，
  全部防路径穿越（拒绝 `../` 逃逸与绝对路径）
- 分享链接记录：随机 token、只读、过期时间、访问次数、可撤销；
  开启 HTTP 服务时 `/s/<token>` 可下载，未开启时只是记录（界面与 CLI 均诚实说明）
- 回收站：删除移入 `.trash` 带原路径元数据，可恢复；清空需确认
- 配额：总大小/文件数/分类统计，配额上限设置，超限拒绝上传
- 搜索：文件名递归搜索
- 版本保留：覆盖同名文件时旧版存 `.versions` 带时间戳，可列出/恢复（恢复前当前版也留档）
- 局域网 HTTP 文件服务（可选，默认关）：只读浏览 + 分享链接下载；
  **开启后局域网内任何人都能浏览/下载（无密码），开启时明示风险，用完关闭**
- 分享提取码 + 下载次数上限（提取码只存加盐哈希；HTTP 访问加 `?code=提取码`）
- 收藏/星标、最近活动日志；重命名/移动后收藏与分享自动跟随新路径
- 存储分析：SHA-256 重复文件组（只报告不自动删）、大文件排行、文件信息（含 SHA-256）
- 复制文件/文件夹、多文件/文件夹打包 ZIP 导出；上传同名可自动加 `(1)` 序号
- 搜索过滤（分类/扩展名/大小）+ 文本内容搜索；回收站超期/版本保留份数清理（需确认）
- HTTP 流式 + Range 分段下载、安全类型内联预览（`?preview=1`，html/svg 等不内联）
- 只读完整性体检 `integrity`：核对分享/收藏/回收站引用是否悬空、回收站与版本区
  孤儿文件、空文件/不可读文件（断链、指向根外链接）、配额与实际占用对账，问题按
  类型分组报告，健康时明示 ok；**只报告绝不自动修复/删除**（学 Seafile fsck 默认
  只读、Nextcloud integrity 分组报告）
- 内容哈希基线防静默损坏（bit rot）：`baseline record` 在内容已知良好时扫描
  files 区普通文件（符号链接跳过计数，不含基线本身/回收站/版本区）建 SHA-256
  清单存 `hash-baseline.json`（原子写）；已有基线默认拒绝覆盖，须 `--yes`
  显式重建，**绝不自动把变化当新基线**。`baseline verify` 只读全读重算对比
  （scrub），分组报告 ok/changed/missing/new/unreadable；无基线/基线损坏
  明示报错，changed 只报告不自动修复（合法修改也会报 changed，人工确认后
  才重建基线）。`integrity` 有基线时自动带上这项全读校验
- 回收站保留策略 `trash-retention`（retention obligation 本地版，学 Nextcloud
  Deleted Files）：`--min-days`（默认 30）最小保留期内永不删，哪怕超容量，
  报告明示被保护的条数/字节；`--max-days` 到期可删；`--max-trash-bytes` 或
  `--max-trash-percent`（剩余配额的百分比，剩余配额=配额-files 区占用，
  未设配额时无法计算并报错、不编造分母）超容量时从最旧开始删已过最小保留期
  的条目直至达标。**默认只预览不删**，逐条分组 eligible/protected_by_min/kept
  并报将释放字节与删后预计大小，`--yes` 才真删且只删 eligible；非法参数
  （负数、max<min、percent 越界等）报错不删。版本区同口径只预览不删
- 版本分级稀疏保留 `prune-versions --staggered`（学 Nextcloud versions
  稀疏化）：每文件版本链独立按年龄分档、每窗口留最新 1 个，实际档位为
  首1秒每1秒 / 首10秒每2秒 / 首1分钟每10秒 / 首1小时每1分钟 /
  首24小时每1小时 / 首30天每1天 / 30天后每7天（窗口按版本时间戳对齐）。
  `--min-keep-days D` 内全留、每文件最新 2 份保底永不删、未来时间戳与
  解析不了文件名的版本不删；`--max-age-days N` 时年龄严格大于 N 且未受
  保护才可删，不给则只稀疏不超龄删。**默认只预览**（逐文件汇总将删
  份数/释放字节与逐份理由），`--yes` 才真删；`--all` 全库一并处理；
  与 `--keep N` 互斥，冲突报错不删。GUI 有「版本稀疏清理」按钮
  （全库默认策略，预览→确认→执行）

## 用法
```bash
python puppy_drive.py                 # GUI
python puppy_drive.py --cli demo      # 临时目录全流程演示（含真起 HTTP 验证）
python puppy_drive.py --cli list / upload <文件> [目录] / download <路径> <目标>
python puppy_drive.py --cli share <路径> --hours 24
python puppy_drive.py --cli serve --port 8765   # 局域网只读服务（先读警告）
python puppy_drive.py --cli stats / quota <字节> / trash / search 关键词
python puppy_drive.py --cli share <路径> --password 提取码 --max-downloads 3
python puppy_drive.py --cli star <路径> / favorites / activity / duplicates / largest
python puppy_drive.py --cli copy <路径> <目标目录> / export-zip <输出.zip> <路径...>
python puppy_drive.py --cli content-search 关键词 / info <路径>
python puppy_drive.py --cli purge-trash --days 30 --yes / prune-versions <路径> --keep 5 --yes
python puppy_drive.py --cli integrity [--json]   # 只读体检，有问题退出码 1
python puppy_drive.py --cli baseline record [--yes]  # 建哈希基线（已有基线须 --yes 才覆盖重建）
python puppy_drive.py --cli baseline verify [--json] # 只读全读 scrub；changed/missing/unreadable/无基线退出码 1
python puppy_drive.py --cli trash-retention [--min-days 30] [--max-days 90] [--max-trash-bytes N | --max-trash-percent 50] [--yes] [--json]  # 默认预览，--yes 才真删
python puppy_drive.py --cli prune-versions <路径> --staggered [--max-age-days 365] [--min-keep-days 7] [--yes] [--json]  # 单文件稀疏保留，默认预览
python puppy_drive.py --cli prune-versions --staggered --all [--max-age-days 365] [--yes]  # 全库所有版本链
```
数据默认 `~/.puppy-drive`（files/ 为网盘根目录），可用 `--data-dir` 指定。

## 诚实短板
不是 Nextcloud：无多用户账号、无 WebDAV、无块级去重/增量同步、无在线协作编辑、
无公网分享、无秒传硬链接去重（只做重复报告）、无全文索引/OCR/缩略图转码；HTTP 服务无登录密码只适合可信局域网临时使用（分享可单独设提取码）。
完整性体检的引用/孤儿检查只试开读 1 字节；内容静默损坏靠哈希基线全读 scrub 查，
但基线存本地同盘（盘坏基线一起坏）、基线本身被篡改查不出、合法修改会误报 changed、
全读大文件慢、回收站/版本区不在基线范围，且不提供自动修复（报告后由用户决定）；
未建基线时查不出静默损坏，报告会明示。空文件/孤儿版本可能是有意保留，只提示确认。
回收站保留策略与版本稀疏保留都是手动命令、不自动定时清理，也没有
Nextcloud 的 `trashbin_retention_obligation` 配置语法（用参数等价表达）；
容量上限仍只套回收站、不套版本区（版本区无空间上限自动删最旧）；
无命名版本功能（Nextcloud 命名版本永不删，这里没有可命名的版本）；
稀疏窗口按时间戳对齐、不是自然日/自然周，版本文件名时间戳是本地时间
无时区标记（改时区/时钟回拨会影响计龄；未来时间戳保护不删）；
GUI 稀疏清理只能用默认策略，带 --max-age-days/--min-keep-days 走 CLI；
恢复仍是回原路径、同名报错，没有原目录不存在回根目录/同名自动唯一名；
记录损坏/孤儿文件本命令不删，只报告。详见 RESEARCH.md。

## 测试 / 打包
`python -m unittest discover -s tests -v`（含真起本地端口请求验证）；
`python build.py`（PyInstaller onefile）。
