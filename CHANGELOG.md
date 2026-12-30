# 更新日志

## v1.0.0
### 2026-12-29 小优化（不升版，版本分级稀疏保留）
- 版本稀疏保留（学 Nextcloud versions 按年龄稀疏化 + versions_retention_
  obligation 的至少保留语义，对照 Syncthing staggered 的区间口径后选
  Nextcloud「每窗口留最新」；只学语义自写代码）：
  `prune_versions_staggered()` + CLI `prune-versions [路径] --staggered
  [--all][--max-age-days N][--min-keep-days D][--yes][--json]`
- 实际档位表（不简化极细档）：首1秒每1秒、首10秒每2秒、首1分钟每10秒、
  首1小时每1分钟、首24小时每1小时、首30天每1天、30天后每7天，各窗口
  留最新1个；窗口按版本时间戳对齐（timestamp//窗口秒），每文件版本链
  独立套用。版本时间以文件名时间戳 `<YYYYMMDDHHMMSS>_<毫秒>_<原名>`
  为准，解析不了/后缀与主文件不符/符号链接/非普通文件一律不删并计数
- 保护优先：未来时间戳不删；年龄 < --min-keep-days 全留；每文件最新
  2 份保底永不删（哪怕超龄，绝不删光）。--max-age-days 给定时年龄
  严格大于它且未受保护才可删（等于不算超龄）；不给=只稀疏不超龄删
  （与 Syncthing maxAge=0 表永久不同，这里 0=除保底/保护外全删，明示）
- 默认只预览（逐文件汇总将删份数/释放字节 + 逐份理由：哪档窗口/超龄/
  保底/最小保留），`--yes` 才真删且只删 eligible，删除前复核仍在
  .versions 内；--all 全库一并处理（孤儿版本链纳入并标注主文件已不
  存在，.versions 根目录散落文件不删计数）；与 --keep 互斥，冲突/
  非法参数（负数、max<min、NaN 等）报错不删；旧 --keep 行为不变
- GUI 新增「版本稀疏清理」按钮（全库默认策略：预览汇总→确认→执行；
  带参数走 CLI）；手动命令不自动定时删
- 短板如实记：容量上限仍只套回收站不套版本区、无命名版本（Nextcloud
  命名版本永不删本项目无此功能）、窗口按时间戳对齐非自然日/周、
  文件名时间戳为本地时间无时区（改时区/时钟回拨会影响计龄，未来
  时间戳已保护不删）、GUI 只能用默认策略
- 新增测试 9 个（七档窗口留最新/保底+max-age 边界/min-keep 全留与
  边界/未来+非法不删/预览不删与 --yes 真删/非法参数不删/全库汇总+
  散落/CLI 冲突与 --keep 回归/CLI 预览+JSON+真删+help），测试 42 → 51
### 2026-12-29 小优化（不升版）
- 回收站保留策略 retention obligation 本地版（学 Nextcloud Deleted Files：
  默认至少保留 30 天、回收站上限为剩余配额 50%、超限从最旧删但未过最小
  保留期不可删、retention obligation 可配 min/max；只学语义自写代码）：
  `trash_retention()` + CLI `trash-retention [--min-days 30][--max-days N]
  [--max-trash-bytes N | --max-trash-percent P][--yes][--json]`
- 语义：年龄 < min-days 永不删（哪怕超容量，明示 protected_by_min 条数/
  字节与删后仍超上限多少）；年龄 >= max-days 到期可删；超容量上限从最旧
  开始删已过 min 的条目直至达标（先算到期释放）；默认只预览不删不落盘，
  逐条分组 eligible/protected_by_min/kept + 将释放字节 + 删后预计大小，
  `--yes` 才真删且只删 eligible，删除失败保留记录并明示
- percent 分母为剩余配额（配额-files 区占用，回收站/版本不计入配额，
  与 stats 口径一致）；未设配额时明示无法计算并报错，不编造分母。
  非法参数（负数、max<min、percent 越界、bytes 与 percent 同给、NaN 等）
  在删除前报错，不落盘不删
- 记录损坏（deleted_at/stored 不合法、stored 文件丢失、多记录共用同一
  stored）一律 kept 不删；.trash 孤儿文件计入总占用但不删（integrity 报告）；
  版本区同口径（min 保护/max 到期，年龄按 mtime）只预览，绝不随命令删除
- 短板如实记：手动命令不自动定时清理、无 obligation 配置语法、版本无
  分级稀疏保留、恢复无回根目录/同名唯一名、GUI 无入口（仅 CLI）
- 新增测试 8 个（min 保护超容量/max 到期与边界/容量最旧优先只删够/
  --yes 只删 eligible/非法参数不删/percent 剩余配额分母/CLI 预览+真删+
  JSON+help/孤儿+坏记录+版本只预览），测试 34 → 42
### 2026-12-28 小优化（不升版）
- 内容哈希基线防静默损坏（学 backup.mrplanb.com 的 sha256sum 清单/scrub、
  hvr.biz 分块哈希、skills.lc 基线 manifest、runbook.academy 完整性分层）：
  `record_hash_baseline()` 扫描 files 区普通文件（符号链接/非普通文件跳过计数，
  不含基线本身/回收站/版本区）逐文件 SHA-256+大小+相对路径存 data_dir 下
  `hash-baseline.json`（原子写）；已有基线默认拒绝覆盖，须 force/`--yes`
  显式重建并报告旧基线时间与文件数，绝不自动把变化当新基线
- `verify_hash_baseline()` 只读全读重算 scrub：ok/changed（含大小是否变）/
  missing/new/unreadable 分组计数；无基线/基线损坏明示报错不假装健康；
  验证绝不修改基线或任何文件，changed 只报告（合法修改也会报，人工确认后
  才重建）；CLI `baseline record [--yes]`、`baseline verify [--json]`
  （changed/missing/unreadable 或无基线退出码 1）
- `integrity_check` 集成基线：有基线时 changed/missing 纳入
  content_changed/content_missing（基线损坏记 invalid_baseline），
  无基线明示未建基线查不出静默损坏；仍只读
- 短板如实记：基线存本地同盘、基线被篡改查不出、合法修改误报 changed、
  全读大文件慢、无自动修复、回收站/版本区不在基线范围
- 新增测试 7 个（建基线范围/同大小改一字节/missing+new/无基线明示/
  拒绝覆盖与 force/验证只读与损坏基线/符号链接跳过与 CLI 退出码），
  测试 27 → 34
### 2026-12-27 小优化（不升版）
- 只读完整性体检 `integrity_check` + CLI `integrity [--json]`（学 Seafile fsck 默认只读
  报告、Nextcloud integrity 分组报告）：分享/收藏/回收站悬空引用、回收站/版本区孤儿、
  空文件/不可读（断链、根外链接）、重复引用、meta.json 损坏、配额与实际占用对账，
  按 missing_reference/orphan/empty/unreadable/quota_exceeded 等分组，健康明示 ok，
  有问题 CLI 退出码 1；只报告绝不自动修复/删除（不写 meta、不记日志）
- 短板如实记：无内容哈希基线查不出静默损坏、只试开读 1 字节、无自动修复
- 新增测试 5 个（健康库/悬空引用/孤儿/空+断链+超配额/CLI JSON 与退出码），测试 22 → 27
### 2026-12-23 小优化（不升版）
- 分享提取码（加盐 PBKDF2 哈希存储、不外泄哈希）+ 下载次数上限，HTTP 用 `?code=提取码`
- 收藏/星标（重命名/移动自动跟随、删除自动清理）、最近活动日志（留 500 条）
- 存储分析：SHA-256 重复组报告（只报告不自动删）、大文件排行、回收站/版本占用统计、文件信息含 SHA-256
- 复制文件/文件夹、文件夹/多文件打包 ZIP 导出（禁止导出到网盘内防自打包）
- 上传同名冲突策略 error/overwrite/rename（自动 `名 (1).ext`）
- 搜索过滤（分类/扩展名/大小范围）+ 文本内容搜索（限文本类与 1MB）
- 保留策略：回收站超期清理、版本保留 N 份清理（均需确认，不自动删）
- HTTP 流式发送 + Range 分段（206/416）、安全类型内联预览 `?preview=1`、nosniff、HEAD 不耗分享次数
- CLI/GUI 同步接上以上功能；测试 12 → 22
- 首版：本地文件管理（防路径穿越）、分享链接记录（token/只读/过期/撤销/访问计数）
- 回收站（恢复/清空需确认）、配额统计与超限拒绝、递归搜索
- 版本保留（覆盖留档、可恢复）、可选局域网 HTTP 只读服务（默认关、开启明示风险）
- tkinter GUI + CLI（含 demo），纯标准库，无广告无会员
