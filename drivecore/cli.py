import argparse, json, sys, tempfile, time, urllib.request
from pathlib import Path
from .core import Drive


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def demo():
    with tempfile.TemporaryDirectory() as td:
        d = Drive(Path(td) / "drive")
        src = Path(td) / "hello.txt"; src.write_text("你好，小狗网盘", encoding="utf-8")
        d.mkdir("文档")
        print("上传:", d.upload(src, "文档"))
        share = d.create_share("文档/hello.txt", expires_hours=1)
        print("分享 token:", share["token"], "（未开 HTTP 时只是记录）")
        port = d.start_server(host="127.0.0.1", port=0)
        print(Drive.SERVER_WARNING)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{share['token']}", timeout=5) as r:
                print("HTTP 分享下载内容:", r.read().decode("utf-8"))
        finally:
            d.stop_server()
        print("HTTP 服务已关闭")
        print("收藏:", d.set_starred("文档/hello.txt"), d.list_favorites())
        print("重复组:", d.find_duplicates(), "大文件:", d.largest_files(3))
        print("内容搜索:", d.search_content("小狗网盘"))
        print("打包:", d.export_zip(["文档"], Path(td) / "out.zip"))
        tid = d.delete("文档/hello.txt")
        print("已移入回收站:", d.list_trash())
        print("恢复:", d.restore_trash(tid))
        _print(d.stats())
        print("演示完成")
    return 0


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        from .gui import run_gui
        return run_gui()
    if argv and argv[0] == "--cli":
        argv = argv[1:]
    p = argparse.ArgumentParser(prog="puppy-drive", description="小狗网盘（本地优先，无广告）")
    p.add_argument("--data-dir")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("list"); s.add_argument("path", nargs="?", default="")
    s = sub.add_parser("mkdir"); s.add_argument("path")
    s = sub.add_parser("upload"); s.add_argument("src"); s.add_argument("dest_dir", nargs="?", default="")
    s.add_argument("--overwrite", action="store_true")
    s.add_argument("--conflict", choices=["error", "overwrite", "rename"])
    s = sub.add_parser("download"); s.add_argument("path"); s.add_argument("dest")
    s = sub.add_parser("rename"); s.add_argument("path"); s.add_argument("new_name")
    s = sub.add_parser("move"); s.add_argument("path"); s.add_argument("dest_dir")
    s = sub.add_parser("delete"); s.add_argument("path")
    sub.add_parser("trash")
    s = sub.add_parser("restore"); s.add_argument("trash_id")
    s = sub.add_parser("empty-trash"); s.add_argument("--yes", action="store_true")
    s = sub.add_parser("search"); s.add_argument("keyword", nargs="?", default="")
    s.add_argument("--category"); s.add_argument("--ext")
    s.add_argument("--min-size", type=int); s.add_argument("--max-size", type=int)
    s = sub.add_parser("content-search"); s.add_argument("keyword")
    s = sub.add_parser("copy"); s.add_argument("path"); s.add_argument("dest_dir")
    s.add_argument("--name")
    s = sub.add_parser("export-zip"); s.add_argument("dest"); s.add_argument("paths", nargs="+")
    s = sub.add_parser("star"); s.add_argument("path")
    s = sub.add_parser("unstar"); s.add_argument("path")
    sub.add_parser("favorites")
    s = sub.add_parser("activity"); s.add_argument("--limit", type=int, default=50)
    sub.add_parser("duplicates")
    s = sub.add_parser("largest"); s.add_argument("--limit", type=int, default=20)
    s = sub.add_parser("info"); s.add_argument("path")
    s = sub.add_parser("purge-trash"); s.add_argument("--days", type=float, default=30)
    s.add_argument("--yes", action="store_true")
    s = sub.add_parser(
        "prune-versions",
        help="清理旧版本：--keep N 只留最新 N 份（须 --yes）；或 --staggered "
             "分级稀疏保留（默认只预览，--yes 才真删）")
    s.add_argument("path", nargs="?", default=None,
                   help="文件在网盘内的相对路径（--all 全库时不要给）")
    s.add_argument("--keep", type=int, default=None,
                   help="只留最新 N 份（不给默认 5；与 --staggered 互斥）")
    s.add_argument("--staggered", action="store_true",
                   help="分级稀疏保留：首1秒/首10秒/首1分钟/首1小时/首24小时/"
                        "首30天/30天后逐档每窗口留最新1个，每文件最新2份保底")
    s.add_argument("--all", action="store_true", dest="all_files",
                   help="全库所有文件的版本链一并处理（须与 --staggered 同用，"
                        "不要给 path）")
    s.add_argument("--max-age-days", type=float, default=None,
                   help="超龄上限天数（可选，须与 --staggered 同用）：年龄严格"
                        "大于此值且未受保护的版本可删；不给=只稀疏不超龄删")
    s.add_argument("--min-keep-days", type=float, default=None,
                   help="最小保留天数（可选，须与 --staggered 同用，默认 0）："
                        "年龄小于此值的版本全留")
    s.add_argument("--yes", action="store_true",
                   help="确认真删；--keep 模式不加拒绝执行，--staggered "
                        "模式不加只预览不删")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s = sub.add_parser(
        "trash-retention",
        help="回收站保留策略：最小保留期保护+到期/超容量清理（默认只预览，--yes 才真删）")
    s.add_argument("--min-days", type=float, default=30,
                   help="最小保留天数（默认 30）：年龄小于此值的条目永不删，哪怕超容量")
    s.add_argument("--max-days", type=float, default=None,
                   help="到期天数（可选，须 >= --min-days）：年龄达到此值的条目可删")
    s.add_argument("--max-trash-bytes", type=int, default=None,
                   help="回收站容量上限字节（可选）：超限从最旧开始删已过最小保留期的条目")
    s.add_argument("--max-trash-percent", type=float, default=None,
                   help="回收站容量上限为剩余配额的百分比 0~100（可选，与 "
                        "--max-trash-bytes 二选一；剩余配额=配额-files 区占用，"
                        "未设配额时无法计算并报错）")
    s.add_argument("--yes", action="store_true",
                   help="确认真删（只删预览判定 eligible 的条目）；不加只预览不删")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    sub.add_parser("stats")
    s = sub.add_parser("integrity", help="只读完整性体检（只报告不修复；有哈希基线时含全读 scrub）")
    s.add_argument("--json", action="store_true", help="输出 JSON")
    s = sub.add_parser("baseline",
                       help="内容哈希基线防静默损坏：record 建基线 / verify 只读全读校验")
    bsub = s.add_subparsers(dest="baseline_cmd", required=True)
    bs = bsub.add_parser("record",
                         help="扫描 files 区普通文件建 SHA-256 基线（已有基线默认拒绝覆盖）")
    bs.add_argument("--yes", action="store_true",
                    help="确认覆盖已有基线重建（请先 verify 并人工确认变化是合法修改）")
    bs = bsub.add_parser("verify",
                         help="只读全读重算与基线对比（不改基线/任何文件；changed/missing/unreadable 或无基线时退出码 1）")
    bs.add_argument("--json", action="store_true", help="输出 JSON")
    s = sub.add_parser("quota"); s.add_argument("bytes", type=int)
    s = sub.add_parser("share"); s.add_argument("path"); s.add_argument("--hours", type=float, default=24)
    s.add_argument("--password", help="提取码（可选）")
    s.add_argument("--max-downloads", type=int, default=0, help="下载次数上限，0=不限")
    sub.add_parser("shares")
    s = sub.add_parser("revoke"); s.add_argument("token")
    s = sub.add_parser("versions"); s.add_argument("path")
    s = sub.add_parser("restore-version"); s.add_argument("path"); s.add_argument("version")
    s = sub.add_parser("serve"); s.add_argument("--port", type=int, default=8765)
    sub.add_parser("demo")
    args = p.parse_args(argv)
    if args.cmd == "prune-versions":
        # 互斥/搭配校验在打开网盘之前做：冲突直接报错，绝不删任何版本
        conflict = None
        if args.staggered and args.keep is not None:
            conflict = "--staggered 与 --keep 互斥，只能选一种清理方式"
        elif args.all_files and not args.staggered:
            conflict = "--all 须与 --staggered 同用（全库稀疏保留）"
        elif args.all_files and args.path:
            conflict = "--all 全库模式不要再给 path"
        elif not args.all_files and not args.path:
            conflict = "请给文件 path，或用 --staggered --all 全库处理"
        elif not args.staggered and (args.max_age_days is not None
                                     or args.min_keep_days is not None):
            conflict = "--max-age-days/--min-keep-days 须与 --staggered 同用"
        if conflict:
            print(f"错误: {conflict}（未删除任何版本）", file=sys.stderr)
            return 1
    if args.cmd == "demo":
        return demo()
    d = Drive(args.data_dir)
    try:
        if args.cmd == "list": _print(d.list_dir(args.path))
        elif args.cmd == "mkdir": print("已创建:", d.mkdir(args.path))
        elif args.cmd == "upload": print("已上传:", d.upload(args.src, args.dest_dir, args.overwrite, conflict=args.conflict))
        elif args.cmd == "copy": print("已复制:", d.copy(args.path, args.dest_dir, args.name))
        elif args.cmd == "export-zip": _print(d.export_zip(args.paths, args.dest))
        elif args.cmd == "star": print("已收藏:", d.set_starred(args.path, True))
        elif args.cmd == "unstar": d.set_starred(args.path, False); print("已取消收藏")
        elif args.cmd == "favorites": _print(d.list_favorites())
        elif args.cmd == "activity": _print(d.list_activity(args.limit))
        elif args.cmd == "duplicates": _print(d.find_duplicates())
        elif args.cmd == "largest": _print(d.largest_files(args.limit))
        elif args.cmd == "info": _print(d.file_info(args.path))
        elif args.cmd == "purge-trash": print(f"已清理过期回收站 {d.purge_trash(args.days, confirm=args.yes)} 项")
        elif args.cmd == "prune-versions" and not args.staggered:
            deleted = d.prune_versions(
                args.path, keep=5 if args.keep is None else args.keep,
                confirm=args.yes)
            if args.json:
                _print({"mode": "keep",
                        "keep": 5 if args.keep is None else args.keep,
                        "deleted_count": deleted})
            else:
                print(f"已清理旧版本 {deleted} 份")
        elif args.cmd == "prune-versions":
            report = d.prune_versions_staggered(
                rel=args.path, all_files=args.all_files,
                max_age_days=args.max_age_days,
                min_keep_days=0 if args.min_keep_days is None
                else args.min_keep_days,
                confirm=args.yes)
            if args.json:
                _print(report)
            else:
                pol, sm = report["policy"], report["summary"]
                print("版本分级稀疏保留"
                      + ("（全库）" if pol["all_files"] else f"（{pol['path']}）")
                      + ("（预览，未删除任何版本）" if report["dry_run"]
                         else "（已执行删除）"))
                print("档位：" + "；".join(b["label"] for b in pol["bands"]))
                print(f"策略：每文件最新 {pol['min_keep_latest']} 份保底"
                      f" / 最小保留 {pol['min_keep_days']} 天"
                      + (f" / 超龄上限 {pol['max_age_days']} 天"
                         if pol["max_age_days"] is not None
                         else " / 未设超龄上限（只稀疏化）"))
                print(f"版本链 {sm['file_count']} 条 / 版本 {sm['version_count']} 份"
                      f" / 共 {sm['total_bytes']} 字节；将删 "
                      f"{sm['eligible_count']} 份/{sm['eligible_bytes']} 字节"
                      f"；保留 {sm['kept_count']} 份"
                      f"（解析不了 {sm['invalid_count']} 份、未来时间戳 "
                      f"{sm['future_count']} 份，均不删）"
                      + (f"；散落文件 {sm['loose_count']} 个不删"
                         if sm["loose_count"] else "")
                      + f"；删后预计 {sm['projected_bytes']} 字节")
                for f in report["files"]:
                    print(f"[{f['path']}] 版本 {f['version_count']} 份"
                          f" / {f['total_bytes']} 字节，将删 "
                          f"{f['eligible_count']} 份/{f['eligible_bytes']} 字节"
                          + ("" if f["owner_exists"]
                             else "（主文件已不存在，孤儿版本链）"))
                    for e in f["entries"]:
                        if e["decision"] == "delete":
                            print(f"  删 {e['name']}（{e['age_days']} 天，"
                                  f"{e['size_bytes']} 字节）：{e['detail']}")
                        elif e["reason"] in ("invalid_name", "invalid_entry",
                                             "future_timestamp"):
                            print(f"  留 {e['name']}：{e['detail']}")
                for e in report["loose_entries"]:
                    print(f"  留 {e['path']}：{e['detail']}")
                if report["applied"]:
                    print(f"已真删 {sm['deleted_count']} 份，释放 "
                          f"{sm['deleted_bytes']} 字节，版本区实际剩余 "
                          f"{sm['actual_bytes_after']} 字节")
                    for err in report["errors"]:
                        print(f"  删除失败（文件保留）{err['path']}: {err['detail']}")
                elif sm["eligible_count"]:
                    print("确认无误后加 --yes 真删（只删上面列出的版本）")
                for note in report["notes"]:
                    print("注:", note)
            return 1 if report["errors"] else 0
        elif args.cmd == "trash-retention":
            report = d.trash_retention(
                min_days=args.min_days, max_days=args.max_days,
                max_trash_bytes=args.max_trash_bytes,
                max_trash_percent=args.max_trash_percent, confirm=args.yes)
            if args.json:
                _print(report)
            else:
                pol, sm = report["policy"], report["summary"]
                print("回收站保留策略" + ("（预览，未删除任何条目）" if report["dry_run"]
                                         else "（已执行删除）"))
                print(f"策略：最小保留 {pol['min_days']} 天"
                      + (f" / 到期 {pol['max_days']} 天" if pol["max_days"] is not None
                         else " / 未设到期")
                      + (f" / 容量上限 {pol['cap_bytes']} 字节" if pol["cap_bytes"] is not None
                         else " / 未设容量上限"))
                print(f"回收站占用 {sm['total_trash_bytes']} 字节"
                      + (f"（含孤儿 {sm['orphan_bytes']} 字节，不删）"
                         if sm["orphan_count"] else "")
                      + f"；eligible {sm['eligible_count']} 项/{sm['eligible_bytes']} 字节"
                      + f"；被最小保留期保护 {sm['protected_by_min_count']} 项/"
                        f"{sm['protected_by_min_bytes']} 字节（永不删）"
                      + f"；kept {sm['kept_count']} 项/{sm['kept_bytes']} 字节")
                print(f"预计释放 {sm['eligible_bytes']} 字节，删后预计回收站 "
                      f"{sm['projected_trash_bytes']} 字节"
                      + (f"（上限 {sm['cap_bytes']}，删后仍超 "
                         f"{sm['over_cap_after_bytes']} 字节）"
                         if sm["over_cap_after_bytes"] else ""))
                labels = {"eligible": "可删 eligible",
                          "protected_by_min": "最小保留期保护 protected_by_min",
                          "kept": "保留 kept"}
                for kind in ("eligible", "protected_by_min", "kept"):
                    items = report["groups"][kind]
                    if not items:
                        continue
                    print(f"[{labels[kind]}] {len(items)} 项")
                    for it in items:
                        age = (f"{it['age_days']:.2f} 天"
                               if it["age_days"] is not None else "年龄未知")
                        print(f"  - {it['original_path'] or it['stored'] or it['id']}"
                              f"（{age}，{it['size_bytes']} 字节）：{it['detail']}")
                vp = report["versions_preview"]
                print(f"版本区同口径预览（只预览不删）：共 {vp['total_bytes']} 字节，"
                      f"到期可删 {vp['counts']['eligible']} 份/"
                      f"{vp['bytes']['eligible']} 字节，"
                      f"最小保留期保护 {vp['counts']['protected_by_min']} 份，"
                      f"保留 {vp['counts']['kept']} 份")
                if report["applied"]:
                    print(f"已真删 {sm['deleted_count']} 项，释放 "
                          f"{sm['deleted_bytes']} 字节，回收站实际剩余 "
                          f"{sm['actual_trash_bytes_after']} 字节")
                    for err in report["errors"]:
                        print(f"  删除失败（记录保留）{err['stored']}: {err['detail']}")
                elif sm["eligible_count"]:
                    print("确认无误后加 --yes 真删（只删上面 eligible 的条目）")
                for note in report["notes"]:
                    print("注:", note)
            return 1 if report["errors"] else 0
        elif args.cmd == "content-search": _print(d.search_content(args.keyword))
        elif args.cmd == "download": print("已下载到:", d.download(args.path, args.dest))
        elif args.cmd == "rename": print("已重命名:", d.rename(args.path, args.new_name))
        elif args.cmd == "move": print("已移动:", d.move(args.path, args.dest_dir))
        elif args.cmd == "delete": print("已移入回收站，id:", d.delete(args.path))
        elif args.cmd == "trash": _print(d.list_trash())
        elif args.cmd == "restore": print("已恢复:", d.restore_trash(args.trash_id))
        elif args.cmd == "empty-trash": print(f"已清空 {d.empty_trash(confirm=args.yes)} 项")
        elif args.cmd == "search": _print(d.search(args.keyword, category=args.category, ext=args.ext, min_size=args.min_size, max_size=args.max_size))
        elif args.cmd == "stats": _print(d.stats())
        elif args.cmd == "integrity":
            report = d.integrity_check()
            if args.json:
                _print(report)
            else:
                sm = report["summary"]
                if report["ok"]:
                    print("完整性体检：ok（只读，未修改任何文件）")
                else:
                    print(f"完整性体检：发现 {sm['issue_count']} 个问题"
                          "（只读报告，未自动修复/删除）")
                    labels = {"missing_reference": "悬空引用", "orphan": "孤儿文件",
                              "empty": "空文件", "unreadable": "不可读",
                              "quota_exceeded": "配额对账",
                              "duplicate_reference": "重复引用",
                              "invalid_meta": "meta 损坏",
                              "content_changed": "内容与基线不符",
                              "content_missing": "基线文件丢失",
                              "invalid_baseline": "哈希基线损坏"}
                    for kind, items in report["issues"].items():
                        if not items:
                            continue
                        print(f"[{labels.get(kind, kind)}] {len(items)} 项")
                        for it in items:
                            where = it.get("path") or it.get("source", "")
                            src = f"（{it['source']}）" if it.get("source") else ""
                            print(f"  - {where}{src}: {it.get('detail', '')}")
                print(f"文件 {sm['file_count']} 个 / 占用 {sm['total_bytes']} 字节"
                      f" / 配额 {sm['quota_bytes'] or '不限'}"
                      f" / 回收站 {sm['trash_bytes']} 字节"
                      f" / 版本 {sm['versions_bytes']} 字节"
                      f" / 分享 {sm['shares_checked']}、收藏 {sm['favorites_checked']}、"
                      f"回收站记录 {sm['trash_checked']}、版本文件 "
                      f"{sm['version_files_checked']} 已核对")
                for note in report["notes"]:
                    print("注:", note)
            return 0 if report["ok"] else 1
        elif args.cmd == "baseline" and args.baseline_cmd == "record":
            r = d.record_hash_baseline(force=args.yes)
            print(f"哈希基线已记录：{r['file_count']} 个文件 / {r['total_bytes']} 字节"
                  f" / 跳过 {r['skipped_count']} 项（符号链接/非普通文件/读不了，未纳入）")
            print(f"范围：{r['scope']}")
            print(f"基线文件：{r['baseline_path']}")
            if r["previous"]:
                prev = r["previous"]
                if prev.get("invalid"):
                    print(f"已覆盖损坏的旧基线（{prev['detail']}）")
                else:
                    print("已覆盖旧基线（记录于 "
                          + time.strftime("%Y-%m-%d %H:%M:%S",
                                          time.localtime(prev["recorded_at"]))
                          + f"，含 {prev['file_count']} 个文件）")
            for s in r["skipped"]:
                print(f"  跳过 {s['path']}: {s['detail']}")
            for note in r["notes"]:
                print("注:", note)
        elif args.cmd == "baseline" and args.baseline_cmd == "verify":
            report = d.verify_hash_baseline()
            if args.json:
                _print(report)
            elif report["status"] in ("no_baseline", "invalid_baseline"):
                print("哈希基线验证：无法验证（只读，未修改任何文件）")
                print("错误:", report["error"])
                for note in report["notes"]:
                    print("注:", note)
            else:
                c = report["counts"]
                when = time.strftime("%Y-%m-%d %H:%M:%S",
                                     time.localtime(report["baseline_recorded_at"]))
                print(f"哈希基线验证（scrub，只读全读）：基线记录于 {when}，"
                      f"基线 {report['baseline_file_count']} 个文件 / "
                      f"{report['baseline_total_bytes']} 字节，"
                      f"当前 files 区 {report['total_bytes']} 字节")
                print(f"ok {c['ok']} / changed {c['changed']} / "
                      f"missing {c['missing']} / new {c['new']} / "
                      f"unreadable {c['unreadable']} / skipped {c['skipped']}")
                labels = {"changed": "内容已变", "missing": "基线文件丢失",
                          "new": "基线后新增", "unreadable": "无法验证",
                          "skipped": "跳过（未纳入基线）"}
                for kind in ("changed", "missing", "unreadable", "new", "skipped"):
                    items = report["groups"][kind]
                    if not items:
                        continue
                    print(f"[{labels[kind]}] {len(items)} 项")
                    for it in items:
                        print(f"  - {it['path']}: {it.get('detail', '')}")
                print("结论:", "ok（与基线一致）" if report["ok"]
                      else "发现问题（只报告，未自动修复/未更新基线）")
                for note in report["notes"]:
                    print("注:", note)
            return 0 if report["ok"] else 1
        elif args.cmd == "quota": d.set_quota(args.bytes); print("配额已设置（0=不限）")
        elif args.cmd == "share":
            s = d.create_share(args.path, args.hours, password=args.password,
                               max_downloads=args.max_downloads); _print(s)
            print("提示：需开启 HTTP 服务（serve）后 /s/<token> 才能下载"
                  + ("，带提取码时加 ?code=提取码" if args.password else "")
                  + "；未开启时只是分享记录。")
        elif args.cmd == "shares": _print(d.list_shares())
        elif args.cmd == "revoke": d.revoke_share(args.token); print("已撤销分享")
        elif args.cmd == "versions": _print(d.list_versions(args.path))
        elif args.cmd == "restore-version": print("已恢复版本:", d.restore_version(args.path, args.version))
        elif args.cmd == "serve":
            print(Drive.SERVER_WARNING)
            port = d.start_server(port=args.port)
            print(f"只读 HTTP 服务已启动: http://<本机局域网IP>:{port}/  按 Ctrl+C 停止")
            try:
                d._server_thread.join()
            except KeyboardInterrupt:
                d.stop_server(); print("已停止")
    except (ValueError, KeyError, FileNotFoundError) as e:
        print(f"错误: {e}", file=sys.stderr); return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
