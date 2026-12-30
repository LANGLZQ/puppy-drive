import contextlib, io, json, os, sys, tempfile, time, unittest
import urllib.request, urllib.error, zipfile
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from drivecore.core import Drive
from drivecore.cli import main as cli_main


class TestDrive(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.base = Path(self.td.name)
        self.d = Drive(self.base / "drive")

    def tearDown(self):
        self.d.stop_server(); self.td.cleanup()

    def src(self, name, content="hello"):
        p = self.base / name; p.write_text(content, encoding="utf-8"); return p

    def symlink(self, target, link):
        # Windows 无符号链接权限时跳过该用例，避免 CI 因权限而非代码失败
        try:
            os.symlink(target, link)
        except (OSError, NotImplementedError) as e:
            self.skipTest(f"当前环境不能创建符号链接: {e}")

    def test_upload_list_download(self):
        self.d.mkdir("文档")
        rel = self.d.upload(self.src("a.txt", "内容A"), "文档")
        self.assertEqual(rel, "文档/a.txt")
        self.assertEqual([i["name"] for i in self.d.list_dir("文档")], ["a.txt"])
        out = self.d.download(rel, self.base / "out")
        self.assertEqual(Path(out).read_text(encoding="utf-8"), "内容A")

    def test_path_traversal_rejected(self):
        for bad in ("../escape.txt", "文档/../../escape", "..\\escape"):
            with self.assertRaises(ValueError):
                self.d.resolve(bad)
        with self.assertRaises(ValueError):
            self.d.download("../secret", self.base / "x")

    def test_rename_and_move(self):
        self.d.upload(self.src("a.txt"))
        self.assertEqual(self.d.rename("a.txt", "b.txt"), "b.txt")
        self.d.mkdir("归档")
        self.assertEqual(self.d.move("b.txt", "归档"), "归档/b.txt")
        with self.assertRaises(ValueError):
            self.d.rename("归档/b.txt", "../evil.txt")

    def test_trash_restore_and_empty_requires_confirm(self):
        self.d.upload(self.src("a.txt", "回收站内容"))
        tid = self.d.delete("a.txt")
        self.assertEqual(self.d.list_dir(""), [])
        self.assertEqual(self.d.list_trash()[0]["original_path"], "a.txt")
        with self.assertRaises(ValueError):
            self.d.empty_trash()  # 未确认拒绝
        self.assertEqual(self.d.restore_trash(tid), "a.txt")
        tid2 = self.d.delete("a.txt")
        self.assertEqual(self.d.empty_trash(confirm=True), 1)
        self.assertEqual(self.d.list_trash(), [])

    def test_quota_rejects_upload(self):
        self.d.set_quota(10)
        with self.assertRaises(ValueError):
            self.d.upload(self.src("big.txt", "x" * 100))
        self.d.upload(self.src("small.txt", "hi"))
        st = self.d.stats()
        self.assertEqual(st["file_count"], 1)
        self.assertGreater(st["quota_used_percent"], 0)

    def test_search_and_stats_categories(self):
        self.d.upload(self.src("photo.png", "img"))
        self.d.upload(self.src("report.pdf", "doc"))
        self.assertEqual(len(self.d.search("PHOTO")), 1)
        st = self.d.stats()
        self.assertIn("图片", st["categories"]); self.assertIn("文档", st["categories"])

    def test_overwrite_keeps_version_and_restore(self):
        self.d.upload(self.src("a.txt", "第一版"))
        with self.assertRaises(ValueError):
            self.d.upload(self.src("a.txt", "第二版"))  # 未确认覆盖拒绝
        self.d.upload(self.src("a.txt", "第二版"), overwrite=True)
        versions = self.d.list_versions("a.txt")
        self.assertEqual(len(versions), 1)
        self.d.restore_version("a.txt", versions[0]["name"])
        out = self.d.download("a.txt", self.base / "o.txt")
        self.assertEqual(Path(out).read_text(encoding="utf-8"), "第一版")

    def test_share_create_resolve_revoke_expire(self):
        self.d.upload(self.src("a.txt", "分享内容"))
        s = self.d.create_share("a.txt", expires_hours=1)
        self.assertEqual(s["permission"], "只读")
        path = self.d.resolve_share(s["token"])
        self.assertEqual(path.read_text(encoding="utf-8"), "分享内容")
        self.assertEqual(self.d.list_shares()[0]["access_count"], 1)
        with self.assertRaises(ValueError):  # 过期
            self.d.resolve_share(s["token"], now=time.time() + 7200)
        self.d.revoke_share(s["token"])
        with self.assertRaises(KeyError):
            self.d.resolve_share(s["token"])

    def test_http_server_browse_share_and_traversal(self):
        self.d.mkdir("文档")
        self.d.upload(self.src("a.txt", "HTTP内容"), "文档")
        s = self.d.create_share("文档/a.txt", expires_hours=1)
        self.assertFalse(self.d.server_running)  # 默认关
        port = self.d.start_server(host="127.0.0.1", port=0)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                self.assertIn("文档", r.read().decode("utf-8"))
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{s['token']}", timeout=5) as r:
                self.assertEqual(r.read().decode("utf-8"), "HTTP内容")
            with self.assertRaises(urllib.error.HTTPError):
                urllib.request.urlopen(f"http://127.0.0.1:{port}/f/..%2Fmeta.json", timeout=5)
        finally:
            self.d.stop_server()
        self.assertFalse(self.d.server_running)

    def test_mkdir_existing_rejected(self):
        self.d.mkdir("x")
        with self.assertRaises(ValueError):
            self.d.mkdir("x")

    def test_move_folder_into_itself_rejected(self):
        self.d.mkdir("a")
        with self.assertRaises(ValueError):
            self.d.move("a", "a/b")

    def test_share_only_files(self):
        self.d.mkdir("文件夹")
        with self.assertRaises(ValueError):
            self.d.create_share("文件夹")

    def test_share_password_and_max_downloads(self):
        self.d.upload(self.src("a.txt", "机密"))
        s = self.d.create_share("a.txt", password="提取码123", max_downloads=2)
        self.assertTrue(s["has_password"])
        self.assertNotIn("password_hash", s)  # 不外泄哈希
        self.assertNotIn("password_hash", self.d.list_shares()[0])
        with self.assertRaises(ValueError):
            self.d.resolve_share(s["token"])  # 没提取码
        with self.assertRaises(ValueError):
            self.d.resolve_share(s["token"], password="错的")
        self.d.resolve_share(s["token"], password="提取码123")
        self.d.resolve_share(s["token"], password="提取码123")
        with self.assertRaises(ValueError):  # 第 3 次超上限
            self.d.resolve_share(s["token"], password="提取码123")

    def test_star_favorites_follow_rename_and_delete(self):
        self.d.upload(self.src("a.txt"))
        self.assertTrue(self.d.set_starred("a.txt"))
        self.assertEqual(self.d.list_dir("")[0]["starred"], True)
        self.d.rename("a.txt", "b.txt")
        self.assertEqual([f["path"] for f in self.d.list_favorites()], ["b.txt"])
        self.d.delete("b.txt")
        self.assertEqual(self.d.list_favorites(), [])
        with self.assertRaises(ValueError):
            self.d.set_starred("不存在.txt")

    def test_activity_log(self):
        self.d.mkdir("文档")
        self.d.upload(self.src("a.txt"), "文档")
        actions = [a["action"] for a in self.d.list_activity()]
        self.assertIn("上传", actions); self.assertIn("新建文件夹", actions)

    def test_duplicates_and_largest(self):
        self.d.upload(self.src("a.txt", "相同内容相同内容"))
        self.d.mkdir("子")
        self.d.upload(self.src("b.txt", "相同内容相同内容"), "子")
        self.d.upload(self.src("big.bin", "x" * 5000))
        groups = self.d.find_duplicates()
        self.assertEqual(len(groups), 1)
        self.assertEqual(sorted(groups[0]["paths"]), ["a.txt", "子/b.txt"])
        self.assertGreater(groups[0]["wasted_bytes"], 0)
        self.assertEqual(self.d.largest_files(1)[0]["path"], "big.bin")
        self.assertIn("sha256", self.d.file_info("a.txt"))

    def test_copy_and_export_zip(self):
        self.d.mkdir("文档")
        self.d.upload(self.src("a.txt", "A"), "文档")
        self.assertEqual(self.d.copy("文档", "备份"), "备份/文档")
        with self.assertRaises(ValueError):
            self.d.copy("文档", "文档/内部")
        r = self.d.export_zip(["文档", "备份/文档/a.txt"], self.base / "out.zip")
        self.assertEqual(r["file_count"], 2)
        with zipfile.ZipFile(self.base / "out.zip") as z:
            self.assertIn("文档/a.txt", z.namelist())
        with self.assertRaises(ValueError):  # 不能导出到网盘内
            self.d.export_zip(["文档"], self.d.root / "x.zip")

    def test_upload_conflict_rename(self):
        self.d.upload(self.src("a.txt", "一"))
        self.assertEqual(self.d.upload(self.src("a.txt", "二"), conflict="rename"),
                         "a (1).txt")
        self.assertEqual(self.d.upload(self.src("a.txt", "三"), conflict="rename"),
                         "a (2).txt")
        with self.assertRaises(ValueError):
            self.d.upload(self.src("a.txt"), conflict="乱写")

    def test_search_filters_and_content(self):
        self.d.upload(self.src("note.txt", "里面有小狗关键词"))
        self.d.upload(self.src("photo.png", "x" * 100))
        self.assertEqual(len(self.d.search("", category="图片")), 1)
        self.assertEqual(len(self.d.search("", ext="txt")), 1)
        self.assertEqual(len(self.d.search("", min_size=50)), 1)
        hits = self.d.search_content("小狗关键词")
        self.assertEqual(hits[0]["path"], "note.txt")
        self.assertEqual(self.d.search_content("不存在的词"), [])

    def test_purge_trash_and_prune_versions(self):
        self.d.upload(self.src("a.txt", "旧"))
        tid = self.d.delete("a.txt")
        with self.assertRaises(ValueError):
            self.d.purge_trash(30)  # 未确认
        self.assertEqual(self.d.purge_trash(30, confirm=True), 0)  # 还没超期
        self.assertEqual(
            self.d.purge_trash(30, confirm=True, now=time.time() + 31 * 86400), 1)
        self.d.upload(self.src("v.txt", "1"))
        for i in ("2", "3", "4"):
            self.d.upload(self.src("v.txt", i), overwrite=True)
            time.sleep(0.01)
        self.assertEqual(len(self.d.list_versions("v.txt")), 3)
        with self.assertRaises(ValueError):
            self.d.prune_versions("v.txt", keep=1)
        self.assertEqual(self.d.prune_versions("v.txt", keep=1, confirm=True), 2)
        self.assertEqual(len(self.d.list_versions("v.txt")), 1)

    def _trash_at(self, name, size, age_days, now):
        """造一个指定大小/年龄的回收站条目，返回 trash id。"""
        self.d.upload(self.src(name, "x" * size))
        tid = self.d.delete(name)
        for item in self.d.meta["trash"]:
            if item["id"] == tid:
                item["deleted_at"] = now - age_days * 86400
        self.d._save_meta()
        return tid

    def test_trash_retention_min_protects_even_over_capacity(self):
        now = time.time()
        young = self._trash_at("young.txt", 100, 1, now)    # < min 30，保护
        old = self._trash_at("old.txt", 100, 40, now)       # 已过 min
        meta_before = self.d.meta_path.read_bytes()
        report = self.d.trash_retention(min_days=30, max_trash_bytes=50, now=now)
        self.assertTrue(report["dry_run"])
        sm = report["summary"]
        self.assertEqual((sm["eligible_count"], sm["eligible_bytes"]), (1, 100))
        self.assertEqual([i["id"] for i in report["groups"]["eligible"]], [old])
        self.assertEqual(report["groups"]["eligible"][0]["reason"],
                         "capacity_oldest_first")
        # 超容量也删不掉被保护的：明示保护条数/字节，删后仍超上限
        self.assertEqual((sm["protected_by_min_count"],
                          sm["protected_by_min_bytes"]), (1, 100))
        self.assertEqual([i["id"] for i in report["groups"]["protected_by_min"]],
                         [young])
        self.assertEqual(sm["projected_trash_bytes"], 100)
        self.assertEqual(sm["over_cap_after_bytes"], 50)
        # 预览不删、不落盘
        self.assertEqual(len(self.d.list_trash()), 2)
        self.assertEqual(len(list(self.d.trash_dir.iterdir())), 2)
        self.assertEqual(self.d.meta_path.read_bytes(), meta_before)

    def test_trash_retention_max_days_expiry_and_boundaries(self):
        now = time.time()
        expired = self._trash_at("expired.txt", 10, 90, now)  # == max，到期
        at_min = self._trash_at("atmin.txt", 10, 30, now)     # == min，不保护
        young = self._trash_at("young.txt", 10, 29, now)
        report = self.d.trash_retention(min_days=30, max_days=90, now=now)
        self.assertEqual([i["id"] for i in report["groups"]["eligible"]],
                         [expired])
        self.assertEqual(report["groups"]["eligible"][0]["reason"],
                         "max_days_expired")
        self.assertEqual([i["id"] for i in report["groups"]["kept"]], [at_min])
        self.assertEqual([i["id"] for i in report["groups"]["protected_by_min"]],
                         [young])
        self.assertEqual(report["summary"]["projected_trash_bytes"], 20)
        self.assertEqual(len(self.d.list_trash()), 3)  # 预览不删
        # 无 max 无容量：无删除触发条件，eligible 为空
        idle = self.d.trash_retention(min_days=30, now=now)
        self.assertEqual(idle["summary"]["eligible_count"], 0)
        self.assertTrue(any("disabled" in n for n in idle["notes"]))

    def test_trash_retention_capacity_oldest_first_only_enough(self):
        now = time.time()
        ids = [self._trash_at(f"f{age}.txt", 100, age, now)
               for age in (90, 80, 70, 60)]
        # 总 400、上限 300：只需删最旧 1 项达标，不多删
        report = self.d.trash_retention(min_days=30, max_trash_bytes=300, now=now)
        self.assertEqual([i["id"] for i in report["groups"]["eligible"]],
                         [ids[0]])
        self.assertEqual(report["summary"]["projected_trash_bytes"], 300)
        # 上限 150：从最旧依次删 3 项，剩最新 1 项
        report = self.d.trash_retention(min_days=30, max_trash_bytes=150, now=now)
        self.assertEqual([i["id"] for i in report["groups"]["eligible"]], ids[:3])
        self.assertEqual([i["id"] for i in report["groups"]["kept"]], [ids[3]])
        self.assertEqual(len(self.d.list_trash()), 4)  # 仍是预览

    def test_trash_retention_confirm_deletes_only_eligible(self):
        now = time.time()
        expired = self._trash_at("expired.txt", 10, 100, now)
        kept = self._trash_at("kept.txt", 10, 40, now)
        young = self._trash_at("young.txt", 10, 1, now)
        report = self.d.trash_retention(min_days=30, max_days=90,
                                        confirm=True, now=now)
        self.assertTrue(report["applied"])
        self.assertEqual(report["summary"]["deleted_count"], 1)
        self.assertEqual(report["summary"]["deleted_bytes"], 10)
        self.assertEqual(report["summary"]["actual_trash_bytes_after"], 20)
        self.assertEqual(sorted(i["id"] for i in self.d.list_trash()),
                         sorted([kept, young]))
        self.assertEqual(len(list(self.d.trash_dir.iterdir())), 2)
        self.assertNotIn(expired, [i["id"] for i in self.d.list_trash()])
        # 落盘了：新开 Drive 也只剩 2 条
        self.assertEqual(len(Drive(self.d.data_dir).list_trash()), 2)

    def test_trash_retention_invalid_params_delete_nothing(self):
        now = time.time()
        self._trash_at("a.txt", 10, 100, now)
        meta_before = self.d.meta_path.read_bytes()
        bad_calls = [
            dict(min_days=-1), dict(min_days=float("nan")),
            dict(min_days=30, max_days=29), dict(min_days=30, max_days=-5),
            dict(max_trash_bytes=-1), dict(max_trash_bytes=1.5),
            dict(max_trash_percent=-1), dict(max_trash_percent=101),
            dict(max_trash_bytes=10, max_trash_percent=50),
            dict(max_trash_percent=50),  # 无配额：percent 分母无法计算
        ]
        for kwargs in bad_calls:
            with self.assertRaises(ValueError, msg=str(kwargs)):
                self.d.trash_retention(confirm=True, now=now, **kwargs)
        with self.assertRaisesRegex(ValueError, "无法计算"):
            self.d.trash_retention(max_trash_percent=50, now=now)
        self.assertEqual(len(self.d.list_trash()), 1)
        self.assertEqual(len(list(self.d.trash_dir.iterdir())), 1)
        self.assertEqual(self.d.meta_path.read_bytes(), meta_before)

    def test_trash_retention_percent_of_remaining_quota(self):
        now = time.time()
        self.d.upload(self.src("live.txt", "x" * 200))  # files 区占用 200
        self._trash_at("old.txt", 100, 40, now)
        self.d.set_quota(1000)  # 剩余配额 800，10% => 上限 80 < 回收站 100
        report = self.d.trash_retention(min_days=30, max_trash_percent=10, now=now)
        pol = report["policy"]
        self.assertEqual(pol["cap_source"],
                         "max_trash_percent_of_remaining_quota")
        self.assertEqual((pol["quota_bytes"], pol["files_bytes"],
                          pol["remaining_quota_bytes"], pol["cap_bytes"]),
                         (1000, 200, 800, 80))
        self.assertEqual(report["summary"]["eligible_count"], 1)
        self.assertTrue(any("剩余配额" in n for n in report["notes"]))

    def test_trash_retention_cli_preview_yes_json_and_help(self):
        now = time.time()
        self._trash_at("expired.txt", 10, 100, now)
        self._trash_at("young.txt", 10, 1, now)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir), "trash-retention",
                           "--min-days", "30", "--max-days", "90", "--json"])
        self.assertEqual(rc, 0)
        report = json.loads(out.getvalue())
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["summary"]["eligible_count"], 1)
        self.assertEqual(report["summary"]["protected_by_min_count"], 1)
        self.assertEqual(len(Drive(self.d.data_dir).list_trash()), 2)  # 预览没删
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir), "trash-retention",
                           "--min-days", "30", "--max-days", "90", "--yes"])
        self.assertEqual(rc, 0)
        self.assertIn("已真删 1 项", out.getvalue())
        self.assertIn("被最小保留期保护 1 项", out.getvalue())
        self.assertEqual(len(Drive(self.d.data_dir).list_trash()), 1)
        # 非法参数 CLI 报错退出 1，不删
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = cli_main(["--data-dir", str(self.d.data_dir), "trash-retention",
                           "--min-days", "30", "--max-days", "10", "--yes"])
        self.assertEqual(rc, 1)
        self.assertEqual(len(Drive(self.d.data_dir).list_trash()), 1)
        # --help 可见
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            cli_main(["trash-retention", "--help"])
        self.assertEqual(cm.exception.code, 0)
        for flag in ("--min-days", "--max-days", "--max-trash-bytes",
                     "--max-trash-percent", "--yes", "--json"):
            self.assertIn(flag, out.getvalue())

    def test_trash_retention_orphan_invalid_and_versions_preview_only(self):
        now = time.time()
        self._trash_at("expired.txt", 10, 100, now)
        (self.d.trash_dir / "stray.bin").write_bytes(b"x" * 7)  # 孤儿
        self.d.meta["trash"].append(
            {"id": "bad1", "name": "bad.txt", "original_path": "bad.txt",
             "stored": "bad1_bad.txt", "deleted_at": "昨天", "is_dir": False})
        (self.d.trash_dir / "bad1_bad.txt").write_bytes(b"x" * 5)
        self.d._save_meta()
        # 版本区：一份 100 天前的旧版本（mtime 计龄）
        self.d.upload(self.src("v.txt", "1"))
        self.d.upload(self.src("v.txt", "22"), overwrite=True)
        version_file = next((self.d.versions_dir / "v.txt").iterdir())
        os.utime(version_file, (now - 100 * 86400, now - 100 * 86400))
        report = self.d.trash_retention(min_days=30, max_days=90,
                                        confirm=True, now=now)
        sm = report["summary"]
        self.assertEqual((sm["orphan_count"], sm["orphan_bytes"]), (1, 7))
        self.assertEqual(sm["total_trash_bytes"], 22)
        self.assertEqual(sm["deleted_count"], 1)  # 只删到期的正常条目
        kept_reasons = {i["id"]: i["reason"] for i in report["groups"]["kept"]}
        self.assertEqual(kept_reasons.get("bad1"), "invalid_deleted_at")
        self.assertTrue((self.d.trash_dir / "stray.bin").exists())     # 孤儿不删
        self.assertTrue((self.d.trash_dir / "bad1_bad.txt").exists())  # 坏记录不删
        vp = report["versions_preview"]
        self.assertTrue(vp["preview_only"])
        self.assertEqual(vp["counts"]["eligible"], 1)
        self.assertTrue(version_file.exists())  # 版本只预览，绝不随命令删除

    def test_http_range_preview_and_share_code(self):
        self.d.upload(self.src("a.txt", "0123456789"))
        s = self.d.create_share("a.txt", password="code9", max_downloads=5)
        port = self.d.start_server(host="127.0.0.1", port=0)
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/f/a.txt",
                                         headers={"Range": "bytes=2-5"})
            with urllib.request.urlopen(req, timeout=5) as r:
                self.assertEqual(r.status, 206)
                self.assertEqual(r.read().decode(), "2345")
                self.assertIn("attachment", r.headers["Content-Disposition"])
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/f/a.txt?preview=1", timeout=5) as r:
                self.assertIn("inline", r.headers["Content-Disposition"])
            with self.assertRaises(urllib.error.HTTPError):  # 没提取码
                urllib.request.urlopen(f"http://127.0.0.1:{port}/s/{s['token']}",
                                       timeout=5)
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/s/{s['token']}?code=code9",
                    timeout=5) as r:
                self.assertEqual(r.read().decode(), "0123456789")
            req = urllib.request.Request(f"http://127.0.0.1:{port}/f/a.txt",
                                         headers={"Range": "bytes=999-1000"})
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 416)
        finally:
            self.d.stop_server()

    def test_share_follows_move(self):
        self.d.upload(self.src("a.txt", "内容"))
        s = self.d.create_share("a.txt")
        self.d.mkdir("归档")
        self.d.move("a.txt", "归档")
        self.assertEqual(self.d.list_shares()[0]["path"], "归档/a.txt")
        self.assertEqual(self.d.resolve_share(s["token"]).read_text(
            encoding="utf-8"), "内容")


    def test_integrity_healthy_library_ok(self):
        self.d.upload(self.src("a.txt", "第一版"))
        self.d.upload(self.src("a.txt", "第二版"), overwrite=True)  # 有版本
        self.d.create_share("a.txt")
        self.d.set_starred("a.txt")
        self.d.upload(self.src("gone.txt", "进回收站"))
        self.d.delete("gone.txt")  # 回收站记录与文件对应
        report = self.d.integrity_check()
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["read_only"])
        sm = report["summary"]
        self.assertEqual(sm["issue_count"], 0)
        self.assertEqual(sm["shares_checked"], 1)
        self.assertEqual(sm["favorites_checked"], 1)
        self.assertEqual(sm["trash_checked"], 1)
        self.assertEqual(sm["version_files_checked"], 1)
        self.assertEqual(sm["total_bytes"], len("第二版".encode()))

    def test_integrity_dangling_share_favorite_trash(self):
        self.d.upload(self.src("a.txt", "会被外部删掉"))
        self.d.create_share("a.txt")
        self.d.set_starred("a.txt")
        self.d.upload(self.src("b.txt", "进回收站后丢失"))
        self.d.delete("b.txt")
        # 模拟外部删除：主文件没了（分享/收藏悬空）、回收站存储文件没了
        (self.d.root / "a.txt").unlink()
        for p in self.d.trash_dir.iterdir():
            p.unlink()
        meta_before = self.d.meta_path.read_bytes()
        report = self.d.integrity_check()
        self.assertFalse(report["ok"])
        missing = report["issues"]["missing_reference"]
        self.assertEqual(sorted(i["source"] for i in missing),
                         ["favorite", "share", "trash"])
        # 只报告不修复：记录原样保留，meta 一个字节没动
        self.assertEqual(len(self.d.list_shares()), 1)
        self.assertEqual(len(self.d.list_trash()), 1)
        self.assertEqual(self.d.meta_path.read_bytes(), meta_before)

    def test_integrity_orphans_in_trash_and_versions(self):
        self.d.upload(self.src("a.txt", "正常文件"))
        (self.d.trash_dir / "stray.txt").write_text("无记录", encoding="utf-8")
        ghost = self.d.versions_dir / "ghost.txt"
        ghost.mkdir()
        (ghost / "20200101000000_000_ghost.txt").write_text("旧版", encoding="utf-8")
        (self.d.versions_dir / "loose.bin").write_bytes(b"x")
        report = self.d.integrity_check()
        self.assertFalse(report["ok"])
        orphans = {i["path"] for i in report["issues"]["orphan"]}
        self.assertEqual(orphans, {".trash/stray.txt",
                                   ".versions/ghost.txt/20200101000000_000_ghost.txt",
                                   ".versions/loose.bin"})
        # 只报告不删除：孤儿文件还在
        self.assertTrue((self.d.trash_dir / "stray.txt").exists())
        self.assertTrue((self.d.versions_dir / "loose.bin").exists())

    def test_integrity_empty_unreadable_and_quota(self):
        self.d.upload(self.src("empty.txt", ""))
        self.d.upload(self.src("big.txt", "x" * 100))
        self.d.set_quota(10)  # 事后调小配额，实际占用超限
        self.symlink(self.base / "不存在的目标", self.d.root / "broken.txt")
        report = self.d.integrity_check()
        self.assertFalse(report["ok"])
        self.assertEqual([i["path"] for i in report["issues"]["empty"]],
                         ["empty.txt"])
        self.assertEqual([i["path"] for i in report["issues"]["unreadable"]],
                         ["broken.txt"])
        self.assertEqual(len(report["issues"]["quota_exceeded"]), 1)
        self.assertEqual(report["summary"]["over_quota_bytes"], 90)
        self.assertEqual(report["summary"]["counts_by_type"]["empty"], 1)

    def test_integrity_cli_json_and_exit_code(self):
        self.d.upload(self.src("a.txt", "健康"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "integrity", "--json"])
        self.assertEqual(rc, 0)
        self.assertTrue(json.loads(out.getvalue())["ok"])
        # 制造悬空分享后：退出码 1，人读输出明示只报告不修复
        self.d.create_share("a.txt")
        (self.d.root / "a.txt").unlink()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir), "integrity"])
        self.assertEqual(rc, 1)
        self.assertIn("悬空引用", out.getvalue())
        self.assertIn("未自动修复/删除", out.getvalue())


    def test_baseline_record_and_verify_ok_scope(self):
        self.d.mkdir("文档")
        self.d.upload(self.src("a.txt", "内容A"), "文档")
        self.d.upload(self.src("b.txt", "内容B"))
        self.d.upload(self.src("b.txt", "内容B2"), overwrite=True)  # 版本区有文件
        self.d.upload(self.src("gone.txt", "进回收站"))
        self.d.delete("gone.txt")  # 回收站有文件
        r = self.d.record_hash_baseline()
        self.assertTrue(r["ok"])
        self.assertEqual(r["file_count"], 2)
        self.assertFalse(r["replaced"])
        self.assertTrue(self.d.baseline_path.is_file())
        self.assertEqual(self.d.baseline_path.parent, self.d.data_dir)
        data = json.loads(self.d.baseline_path.read_text(encoding="utf-8"))
        # 范围只含 files 区：不含基线本身/回收站/版本区
        self.assertEqual(sorted(e["path"] for e in data["files"]),
                         ["b.txt", "文档/a.txt"])
        self.assertTrue(all(len(e["sha256"]) == 64 for e in data["files"]))
        v = self.d.verify_hash_baseline()
        self.assertTrue(v["ok"], v)
        self.assertEqual(v["status"], "ok")
        self.assertEqual(v["counts"]["ok"], 2)
        self.assertEqual(v["baseline_file_count"], 2)
        self.assertEqual(v["total_bytes"], v["baseline_total_bytes"])
        self.assertIsNotNone(v["baseline_recorded_at"])
        # integrity 有基线且一致：健康，notes 明示已 scrub
        report = self.d.integrity_check()
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["summary"]["hash_baseline"]["present"])
        self.assertTrue(any("全读校验" in n for n in report["notes"]))

    def test_baseline_changed_same_size_detected(self):
        self.d.upload(self.src("a.txt", "0123456789"))
        self.d.record_hash_baseline()
        target = self.d.root / "a.txt"
        raw = bytearray(target.read_bytes()); raw[3] ^= 0x01  # 改一字节、同大小
        target.write_bytes(bytes(raw))
        v = self.d.verify_hash_baseline()
        self.assertFalse(v["ok"])
        self.assertEqual(v["counts"]["changed"], 1)
        changed = v["groups"]["changed"][0]
        self.assertEqual(changed["path"], "a.txt")
        self.assertFalse(changed["size_changed"])
        self.assertEqual(changed["baseline_size"], changed["current_size"])
        self.assertNotEqual(changed["baseline_sha256"], changed["current_sha256"])
        self.assertIn("合法修改也会报 changed", " ".join(v["notes"]))
        # integrity 纳入 content_changed；再验仍 changed（不自动更新基线）
        report = self.d.integrity_check()
        self.assertFalse(report["ok"])
        self.assertEqual([i["path"] for i in report["issues"]["content_changed"]],
                         ["a.txt"])
        self.assertEqual(self.d.verify_hash_baseline()["counts"]["changed"], 1)

    def test_baseline_missing_and_new(self):
        self.d.upload(self.src("a.txt", "A"))
        self.d.upload(self.src("b.txt", "B"))
        self.d.record_hash_baseline()
        (self.d.root / "a.txt").unlink()  # 外部删掉
        self.d.upload(self.src("c.txt", "基线后新增"))
        v = self.d.verify_hash_baseline()
        self.assertFalse(v["ok"])  # missing 使不 ok
        self.assertEqual([i["path"] for i in v["groups"]["missing"]], ["a.txt"])
        self.assertEqual([i["path"] for i in v["groups"]["new"]], ["c.txt"])
        self.assertEqual(v["counts"]["ok"], 1)
        report = self.d.integrity_check()
        self.assertEqual([i["path"] for i in report["issues"]["content_missing"]],
                         ["a.txt"])
        # 只有 new 时 verify ok（新增不算损坏）
        self.d.record_hash_baseline(force=True)
        self.d.upload(self.src("d.txt", "又新增"))
        v2 = self.d.verify_hash_baseline()
        self.assertTrue(v2["ok"], v2)
        self.assertEqual(v2["counts"]["new"], 1)

    def test_baseline_no_baseline_explicit(self):
        self.d.upload(self.src("a.txt", "健康"))
        v = self.d.verify_hash_baseline()
        self.assertFalse(v["ok"])  # 不假装健康
        self.assertEqual(v["status"], "no_baseline")
        self.assertIn("baseline record", v["error"])
        self.assertFalse(self.d.baseline_path.exists())  # 验证不建基线
        report = self.d.integrity_check()
        self.assertTrue(report["ok"], report)  # 无基线本身不算问题
        self.assertFalse(report["summary"]["hash_baseline"]["present"])
        self.assertTrue(any("未建内容哈希基线" in n for n in report["notes"]))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "baseline", "verify"])
        self.assertEqual(rc, 1)
        self.assertIn("无哈希基线", out.getvalue())

    def test_baseline_refuse_overwrite_and_force_rebuild(self):
        self.d.upload(self.src("a.txt", "A"))
        first = self.d.record_hash_baseline()
        before = self.d.baseline_path.read_bytes()
        with self.assertRaises(ValueError) as cm:
            self.d.record_hash_baseline()  # 默认拒绝覆盖
        self.assertIn("拒绝覆盖", str(cm.exception))
        self.assertIn("1 个文件", str(cm.exception))  # 报告旧基线文件数
        self.assertEqual(self.d.baseline_path.read_bytes(), before)
        self.d.upload(self.src("b.txt", "B"))
        r = self.d.record_hash_baseline(force=True)
        self.assertTrue(r["replaced"])
        self.assertEqual(r["previous"]["file_count"], 1)
        self.assertEqual(r["previous"]["recorded_at"], first["recorded_at"])
        self.assertEqual(r["file_count"], 2)
        self.assertTrue(self.d.verify_hash_baseline()["ok"])

    def test_baseline_verify_read_only_and_corrupt_baseline(self):
        self.d.upload(self.src("a.txt", "0123456789"))
        self.d.record_hash_baseline()
        target = self.d.root / "a.txt"
        raw = bytearray(target.read_bytes()); raw[0] ^= 0x01
        target.write_bytes(bytes(raw))
        before_bytes = self.d.baseline_path.read_bytes()
        before_mtime = self.d.baseline_path.stat().st_mtime_ns
        meta_before = self.d.meta_path.read_bytes() if self.d.meta_path.exists() else None
        self.assertFalse(self.d.verify_hash_baseline()["ok"])
        self.d.integrity_check()
        # 验证/integrity 绝不改基线内容与 mtime，也不改文件/meta
        self.assertEqual(self.d.baseline_path.read_bytes(), before_bytes)
        self.assertEqual(self.d.baseline_path.stat().st_mtime_ns, before_mtime)
        self.assertEqual(target.read_bytes(), bytes(raw))
        if meta_before is not None:
            self.assertEqual(self.d.meta_path.read_bytes(), meta_before)
        # 基线损坏：明示报错，不假装健康；integrity 记 invalid_baseline
        self.d.baseline_path.write_text("{不是JSON", encoding="utf-8")
        v = self.d.verify_hash_baseline()
        self.assertFalse(v["ok"])
        self.assertEqual(v["status"], "invalid_baseline")
        self.assertIn("损坏", v["error"])
        report = self.d.integrity_check()
        self.assertFalse(report["ok"])
        self.assertEqual(len(report["issues"]["invalid_baseline"]), 1)
        with self.assertRaises(ValueError):  # 损坏基线也不默认覆盖
            self.d.record_hash_baseline()
        r = self.d.record_hash_baseline(force=True)  # 显式确认才重建
        self.assertTrue(r["previous"]["invalid"])
        # 重建后基线对应当前（已改）内容，verify ok——这正是必须人工确认的原因
        self.assertTrue(self.d.verify_hash_baseline()["ok"])

    def test_baseline_symlink_skipped_and_cli_flow(self):
        self.d.upload(self.src("a.txt", "0123456789"))
        outside = self.src("outside.txt", "根外")
        self.symlink(outside, self.d.root / "link-out.txt")
        self.symlink(self.d.root / "a.txt", self.d.root / "link-in.txt")
        self.symlink(self.base / "不存在", self.d.root / "link-broken.txt")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "baseline", "record"])
        self.assertEqual(rc, 0)
        self.assertIn("跳过 3 项", out.getvalue())
        data = json.loads(self.d.baseline_path.read_text(encoding="utf-8"))
        self.assertEqual([e["path"] for e in data["files"]], ["a.txt"])
        self.assertEqual(data["skipped_count"], 3)
        # CLI 二次 record 无 --yes 拒绝（退出码 1），--yes 才重建
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "baseline", "record"])
        self.assertEqual(rc, 1)
        self.assertIn("拒绝覆盖", err.getvalue())
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "baseline", "record", "--yes"])
        self.assertEqual(rc, 0)
        # 篡改后 CLI verify --json 退出码 1 且 changed 明示
        target = self.d.root / "a.txt"
        raw = bytearray(target.read_bytes()); raw[5] ^= 0x01
        target.write_bytes(bytes(raw))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "baseline", "verify", "--json"])
        self.assertEqual(rc, 1)
        v = json.loads(out.getvalue())
        self.assertEqual(v["counts"]["changed"], 1)
        # 断链/根外链接在 verify 里是 unreadable，根内链接是 skipped
        self.assertEqual(sorted(i["path"] for i in v["groups"]["unreadable"]),
                         ["link-broken.txt", "link-out.txt"])
        self.assertEqual([i["path"] for i in v["groups"]["skipped"]],
                         ["link-in.txt"])


    # ---------- 版本分级稀疏保留（staggered） ----------
    STAGGERED_NOW = 1814400000  # 对齐所有窗口宽度（1天/7天整除），便于算窗口

    def _version_at(self, owner_rel, ts, size=10, name=None):
        """在 .versions/<owner_rel>/ 造一个指定时间戳的版本文件。"""
        folder = self.d.versions_dir / owner_rel
        folder.mkdir(parents=True, exist_ok=True)
        if name is None:
            owner_name = owner_rel.rsplit("/", 1)[-1]
            name = time.strftime("%Y%m%d%H%M%S", time.localtime(ts)) \
                + f"_{int(ts * 1000) % 1000:03d}_{owner_name}"
        p = folder / name
        p.write_bytes(b"x" * size)
        os.utime(p, (ts, ts))
        return p

    def _versions_by_age(self, owner_rel, age_sizes, now):
        return {age: self._version_at(owner_rel, now - age, size)
                for age, size in age_sizes}

    @staticmethod
    def _entries_by_age(report, path):
        f = next(f for f in report["files"] if f["path"] == path)
        return {int(e["age_seconds"]): e for e in f["entries"]
                if e["age_seconds"] is not None}

    def test_staggered_bands_window_newest_kept(self):
        now = self.STAGGERED_NOW
        self.d.upload(self.src("a.txt", "当前版"))
        ages = [(0, 10), (5, 10), (6, 20), (9, 10), (31, 10), (39, 30),
                (61, 10), (119, 40), (121, 10), (3601, 10), (7199, 50),
                (7201, 10), (86401, 10), (172799, 60), (172801, 10),
                (2592001, 10), (3023999, 70), (3024001, 10)]
        self._versions_by_age("a.txt", ages, now)
        report = self.d.prune_versions_staggered("a.txt", now=now)
        by_age = self._entries_by_age(report, "a.txt")
        # 每档同窗口只留最新：6/39/119/7199/172799/3023999 是同窗口更旧份
        deleted_ages = {age for age, e in by_age.items()
                        if e["decision"] == "delete"}
        self.assertEqual(deleted_ages,
                         {6, 39, 119, 7199, 172799, 3023999})
        for age in deleted_ages:
            self.assertEqual(by_age[age]["reason"], "staggered_duplicate")
        self.assertEqual(report["summary"]["eligible_bytes"], 270)
        # 各档窗口秒数：2秒/10秒/1分钟/1小时/1天/7天
        for age, window in ((9, 2), (31, 10), (61, 60), (3601, 3600),
                            (86401, 86400), (2592001, 604800)):
            self.assertEqual(by_age[age]["window_seconds"], window)
            self.assertEqual(by_age[age]["reason"], "window_representative")
        self.assertIn("首1秒", by_age[0]["band"])
        self.assertEqual(report["policy"]["window_keep"], "newest")
        self.assertEqual(len(report["policy"]["bands"]), 7)
        # 预览不删
        self.assertEqual(len(list((self.d.versions_dir / "a.txt").iterdir())),
                         len(ages))

    def test_staggered_latest_floor_and_max_age_boundary(self):
        now = self.STAGGERED_NOW
        self.d.upload(self.src("a.txt", "当前版"))
        paths = self._versions_by_age(
            "a.txt", [(d * 86400, 10) for d in (40, 50, 60, 70)], now)
        report = self.d.prune_versions_staggered(
            "a.txt", max_age_days=30, now=now)
        by_age = self._entries_by_age(report, "a.txt")
        # 最新2份保底：哪怕超 max-age 也不删，绝不删光
        self.assertEqual(by_age[40 * 86400]["reason"],
                         "protected_latest_floor")
        self.assertEqual(by_age[50 * 86400]["reason"],
                         "protected_latest_floor")
        self.assertEqual({a for a, e in by_age.items()
                          if e["decision"] == "delete"},
                         {60 * 86400, 70 * 86400})
        self.assertEqual(by_age[60 * 86400]["reason"], "max_age_expired")
        # 边界：年龄恰好 == max_age_days 不算超龄（严格大于才删）
        self.d.upload(self.src("b.txt", "当前版"))
        self._versions_by_age(
            "b.txt", [(d * 86400, 10) for d in (1, 2, 30, 31)], now)
        report_b = self.d.prune_versions_staggered(
            "b.txt", max_age_days=30, now=now)
        by_age_b = self._entries_by_age(report_b, "b.txt")
        self.assertEqual(by_age_b[30 * 86400]["decision"], "keep")
        self.assertEqual(by_age_b[31 * 86400]["reason"],
                         "max_age_expired")  # 31 天 > 上限，超龄判定优先
        # 真删只删 eligible，剩保底2份
        done = self.d.prune_versions_staggered(
            "a.txt", max_age_days=30, confirm=True, now=now)
        self.assertEqual(done["summary"]["deleted_count"], 2)
        self.assertTrue(paths[40 * 86400].exists())
        self.assertTrue(paths[50 * 86400].exists())
        self.assertFalse(paths[60 * 86400].exists())
        self.assertFalse(paths[70 * 86400].exists())

    def test_staggered_min_keep_days_protects_all_young(self):
        now = self.STAGGERED_NOW
        self.d.upload(self.src("a.txt", "当前版"))
        self._versions_by_age(
            "a.txt", [(d * 86400, 10) for d in (1, 2, 10, 20)], now)
        report = self.d.prune_versions_staggered(
            "a.txt", min_keep_days=30, max_age_days=90,
            confirm=True, now=now)
        self.assertEqual(report["summary"]["eligible_count"], 0)
        self.assertEqual(report["summary"]["deleted_count"], 0)
        self.assertTrue(all(e["reason"] == "protected_min_keep_days"
                            for e in report["files"][0]["entries"]))
        self.assertEqual(len(list((self.d.versions_dir / "a.txt").iterdir())), 4)
        # 边界：年龄恰好 == min_keep_days 不再受最小保留保护（靠保底留）
        self.d.upload(self.src("b.txt", "当前版"))
        self._versions_by_age(
            "b.txt", [(d * 86400, 10) for d in (10, 11, 20)], now)
        by_age = self._entries_by_age(
            self.d.prune_versions_staggered("b.txt", min_keep_days=10,
                                            now=now), "b.txt")
        self.assertEqual(by_age[10 * 86400]["reason"],
                         "protected_latest_floor")

    def test_staggered_future_and_invalid_never_deleted(self):
        now = self.STAGGERED_NOW
        self.d.upload(self.src("a.txt", "当前版"))
        self._versions_by_age(
            "a.txt", [(d * 86400, 10) for d in (100, 110, 120)], now)
        future = self._version_at("a.txt", now + 3600)  # 未来时间戳
        folder = self.d.versions_dir / "a.txt"
        (folder / "随便放的.txt").write_bytes(b"x" * 3)          # 解析不了
        stamp = time.strftime("%Y%m%d%H%M%S", time.localtime(now - 86400))
        (folder / f"{stamp}_000_other.txt").write_bytes(b"x" * 3)  # 后缀不符
        (folder / "子目录").mkdir()                              # 非版本条目
        invalid_expected = 3
        try:
            os.symlink(folder / "随便放的.txt", folder / "链接.txt")
            invalid_expected = 4
        except (OSError, NotImplementedError):
            pass
        report = self.d.prune_versions_staggered(
            "a.txt", max_age_days=30, confirm=True, now=now)
        sm = report["summary"]
        self.assertEqual(sm["future_count"], 1)
        self.assertEqual(sm["invalid_count"], invalid_expected)
        # 只删真正超龄的 120 天份（100/110 保底）；未来/非法一份不删
        self.assertEqual(sm["deleted_count"], 1)
        self.assertTrue(future.exists())
        self.assertTrue((folder / "随便放的.txt").exists())
        self.assertTrue((folder / f"{stamp}_000_other.txt").exists())
        future_entry = next(e for e in report["files"][0]["entries"]
                            if e["reason"] == "future_timestamp")
        self.assertEqual(future_entry["decision"], "keep")

    def test_staggered_preview_no_delete_then_confirm(self):
        now = self.STAGGERED_NOW
        self.d.upload(self.src("a.txt", "当前版"))
        paths = self._versions_by_age(
            "a.txt", [(d * 86400, 15) for d in (40, 50, 60)], now)
        meta_before = self.d.meta_path.read_bytes()
        activity_before = len(self.d.list_activity(500))
        report = self.d.prune_versions_staggered(
            "a.txt", max_age_days=30, now=now)
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["summary"]["eligible_count"], 1)
        self.assertEqual(report["summary"]["eligible_bytes"], 15)
        self.assertEqual(report["summary"]["projected_bytes"], 30)
        self.assertTrue(paths[60 * 86400].exists())  # 预览不删
        self.assertEqual(self.d.meta_path.read_bytes(), meta_before)
        done = self.d.prune_versions_staggered(
            "a.txt", max_age_days=30, confirm=True, now=now)
        self.assertTrue(done["applied"])
        self.assertEqual(done["summary"]["deleted_count"], 1)
        self.assertEqual(done["summary"]["deleted_bytes"], 15)
        self.assertEqual(done["summary"]["actual_bytes_after"], 30)
        self.assertFalse(paths[60 * 86400].exists())
        self.assertEqual(len(self.d.list_activity(500)), activity_before + 1)

    def test_staggered_invalid_params_delete_nothing(self):
        now = self.STAGGERED_NOW
        self.d.upload(self.src("a.txt", "当前版"))
        self._versions_by_age(
            "a.txt", [(d * 86400, 10) for d in (40, 50, 60)], now)
        bad_calls = [
            dict(rel="a.txt", min_keep_days=-1),
            dict(rel="a.txt", max_age_days=-1),
            dict(rel="a.txt", min_keep_days=30, max_age_days=10),
            dict(rel="a.txt", min_keep_days=float("nan")),
            dict(rel="a.txt", max_age_days=float("inf")),
            dict(rel="a.txt", all_files=True),
            dict(),
            dict(rel=""),
            dict(rel="../escape.txt"),
        ]
        for kwargs in bad_calls:
            with self.assertRaises(ValueError, msg=str(kwargs)):
                self.d.prune_versions_staggered(confirm=True, now=now,
                                                **kwargs)
        self.assertEqual(len(list((self.d.versions_dir / "a.txt").iterdir())), 3)

    def test_staggered_all_files_summary_and_loose(self):
        now = self.STAGGERED_NOW
        self.d.upload(self.src("a.txt", "当前版"))
        self.d.mkdir("文档")
        self.d.upload(self.src("b.txt", "当前版"), "文档")
        self._versions_by_age(
            "a.txt", [(d * 86400, 10) for d in (40, 50, 60)], now)
        self._versions_by_age(
            "文档/b.txt", [(d * 86400, 10) for d in (40, 50, 60, 70)], now)
        self._versions_by_age(  # 主文件已不存在的孤儿版本链
            "ghost.txt", [(d * 86400, 10) for d in (40, 50)], now)
        (self.d.versions_dir / "loose.bin").write_bytes(b"x" * 7)
        (self.d.versions_dir / "空目录").mkdir()
        report = self.d.prune_versions_staggered(
            all_files=True, max_age_days=30, now=now)
        sm = report["summary"]
        self.assertEqual(sm["file_count"], 3)
        self.assertEqual(sm["version_count"], 9)
        self.assertEqual(sm["eligible_count"], 3)   # a 删1 + b 删2 + ghost 删0
        self.assertEqual(sm["eligible_bytes"], 30)
        self.assertEqual(sm["total_bytes"], 97)     # 9*10 + 散落 7
        self.assertEqual(sm["projected_bytes"], 67)
        self.assertEqual((sm["loose_count"], sm["loose_bytes"]), (1, 7))
        self.assertEqual(sm["empty_dir_count"], 1)
        per_file = {f["path"]: f for f in report["files"]}
        self.assertEqual(per_file["a.txt"]["eligible_count"], 1)
        self.assertEqual(per_file["文档/b.txt"]["eligible_count"], 2)
        self.assertEqual(per_file["ghost.txt"]["eligible_count"], 0)
        self.assertTrue(per_file["a.txt"]["owner_exists"])
        self.assertFalse(per_file["ghost.txt"]["owner_exists"])
        # 全库真删：只删 eligible，散落文件保留
        done = self.d.prune_versions_staggered(
            all_files=True, max_age_days=30, confirm=True, now=now)
        self.assertEqual(done["summary"]["deleted_count"], 3)
        self.assertEqual(done["summary"]["actual_bytes_after"], 67)
        self.assertTrue((self.d.versions_dir / "loose.bin").exists())
        self.assertEqual(len(list((self.d.versions_dir / "a.txt").iterdir())), 2)
        self.assertEqual(
            len(list((self.d.versions_dir / "文档" / "b.txt").iterdir())), 2)

    def test_prune_versions_cli_conflicts_and_keep_regression(self):
        now = time.time()
        self.d.upload(self.src("a.txt", "当前版"))
        self._versions_by_age(
            "a.txt", [(d * 86400, 10) for d in (40, 50, 60)], now)
        folder = self.d.versions_dir / "a.txt"
        bad_argv = [
            ["prune-versions", "a.txt", "--staggered", "--keep", "2", "--yes"],
            ["prune-versions", "a.txt", "--staggered", "--all", "--yes"],
            ["prune-versions", "a.txt", "--all", "--yes"],
            ["prune-versions", "a.txt", "--max-age-days", "30", "--yes"],
            ["prune-versions", "--staggered", "--yes"],
        ]
        for argv in bad_argv:
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = cli_main(["--data-dir", str(self.d.data_dir)] + argv)
            self.assertEqual(rc, 1, argv)
            self.assertEqual(len(list(folder.iterdir())), 3, argv)  # 没删
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "prune-versions", "a.txt", "--staggered",
                           "--keep", "2", "--yes"])
        self.assertIn("互斥", err.getvalue())
        # 旧 --keep 行为不变：不加 --yes 拒绝，加 --yes 只留最新 N 份
        with contextlib.redirect_stderr(io.StringIO()):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "prune-versions", "a.txt", "--keep", "2"])
        self.assertEqual(rc, 1)
        self.assertEqual(len(list(folder.iterdir())), 3)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "prune-versions", "a.txt", "--keep", "2", "--yes"])
        self.assertEqual(rc, 0)
        self.assertIn("已清理旧版本 1 份", out.getvalue())
        self.assertEqual(len(list(folder.iterdir())), 2)

    def test_prune_versions_cli_staggered_preview_yes_json_help(self):
        now = time.time()
        self.d.upload(self.src("a.txt", "当前版"))
        self._versions_by_age(
            "a.txt", [(d * 86400, 10) for d in (40, 50, 60)], now)
        folder = self.d.versions_dir / "a.txt"
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "prune-versions", "a.txt", "--staggered",
                           "--max-age-days", "30", "--json"])
        self.assertEqual(rc, 0)
        report = json.loads(out.getvalue())
        self.assertTrue(report["dry_run"])
        self.assertEqual(report["summary"]["eligible_count"], 1)
        self.assertEqual(len(list(folder.iterdir())), 3)  # 预览没删
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "prune-versions", "--staggered", "--all",
                           "--max-age-days", "30"])
        self.assertEqual(rc, 0)
        self.assertIn("将删 1 份", out.getvalue())
        self.assertIn("预览，未删除任何版本", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = cli_main(["--data-dir", str(self.d.data_dir),
                           "prune-versions", "a.txt", "--staggered",
                           "--max-age-days", "30", "--yes"])
        self.assertEqual(rc, 0)
        self.assertIn("已真删 1 份", out.getvalue())
        self.assertEqual(len(list(folder.iterdir())), 2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            cli_main(["prune-versions", "--help"])
        self.assertEqual(cm.exception.code, 0)
        for flag in ("--keep", "--staggered", "--all", "--max-age-days",
                     "--min-keep-days", "--yes", "--json"):
            self.assertIn(flag, out.getvalue())


if __name__ == "__main__":
    unittest.main()
