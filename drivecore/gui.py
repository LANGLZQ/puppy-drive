import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from .core import Drive

BG, ACCENT = "#f4f7fb", "#3b82c4"


class App(tk.Tk):
    def __init__(self, data_dir=None):
        super().__init__()
        self.title("小狗网盘")
        self.geometry("900x580"); self.configure(bg=BG)
        self.drive = Drive(data_dir)
        self.cwd = ""
        self.items = []
        top = tk.Frame(self, bg=BG); top.pack(fill="x", padx=10, pady=8)
        tk.Label(top, text="🐶 小狗网盘（本地）", font=("", 16, "bold"), bg=BG).pack(side="left")
        self.path_label = tk.Label(top, text="/", bg=BG, fg="#555"); self.path_label.pack(side="left", padx=10)
        bar = tk.Frame(self, bg=BG); bar.pack(fill="x", padx=10)
        for text, cmd in [("上传文件", self.upload), ("新建文件夹", self.mkdir),
                          ("下载选中", self.download), ("重命名", self.rename),
                          ("删除到回收站", self.delete), ("回收站", self.trash),
                          ("生成分享记录", self.share), ("搜索", self.search),
                          ("上一级", self.up), ("局域网HTTP开关", self.toggle_server)]:
            tk.Button(bar, text=text, command=cmd, bg=ACCENT, fg="white",
                      relief="flat", padx=7, pady=4).pack(side="left", padx=2, pady=4)
        bar2 = tk.Frame(self, bg=BG); bar2.pack(fill="x", padx=10)
        for text, cmd in [("收藏/取消收藏", self.toggle_star), ("收藏列表", self.favorites),
                          ("最近活动", self.activity), ("重复/大文件", self.storage_report),
                          ("复制选中到…", self.copy_item), ("打包ZIP导出", self.export_zip),
                          ("内容搜索", self.content_search),
                          ("版本稀疏清理", self.prune_versions_staggered)]:
            tk.Button(bar2, text=text, command=cmd, bg="#6b8cae", fg="white",
                      relief="flat", padx=7, pady=4).pack(side="left", padx=2, pady=4)
        self.listbox = tk.Listbox(self, font=("", 11))
        self.listbox.pack(fill="both", expand=True, padx=10, pady=6)
        self.listbox.bind("<Double-Button-1>", self.open_item)
        quota_row = tk.Frame(self, bg=BG); quota_row.pack(fill="x", padx=10)
        tk.Label(quota_row, text="配额：", bg=BG).pack(side="left")
        self.quota_bar = ttk.Progressbar(quota_row, length=300, maximum=100)
        self.quota_bar.pack(side="left", padx=4)
        self.quota_label = tk.Label(quota_row, text="", bg=BG); self.quota_label.pack(side="left")
        self.status = tk.Label(self, text="就绪。双击文件夹进入；删除进回收站，可恢复。",
                               bg=BG, anchor="w")
        self.status.pack(fill="x", padx=10, pady=6)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.refresh()

    def set_status(self, t): self.status.config(text=t)

    def refresh(self):
        self.items = self.drive.list_dir(self.cwd)
        self.listbox.delete(0, "end")
        for i in self.items:
            icon = ("⭐" if i.get("starred") else "") + ("📁" if i["is_dir"] else "📄")
            self.listbox.insert("end", f"{icon} {i['name']}   {'' if i['is_dir'] else str(i['size'])+' 字节'}")
        self.path_label.config(text="/" + self.cwd)
        st = self.drive.stats()
        self.quota_bar["value"] = st["quota_used_percent"]
        quota = f"{st['quota_bytes']/1024/1024:.0f} MB" if st["quota_bytes"] else "不限"
        self.quota_label.config(
            text=f"已用 {st['total_bytes']/1024:.1f} KB / {quota}，{st['file_count']} 个文件")

    def selected(self):
        sel = self.listbox.curselection()
        return self.items[sel[0]] if sel else None

    def open_item(self, _=None):
        item = self.selected()
        if item and item["is_dir"]:
            self.cwd = item["path"]; self.refresh()

    def up(self):
        self.cwd = "/".join(self.cwd.split("/")[:-1]) if "/" in self.cwd else ""
        self.refresh()

    def upload(self):
        src = filedialog.askopenfilename(title="选择要上传的文件")
        if not src: return
        try:
            self.set_status(f"已上传：{self.drive.upload(src, self.cwd)}")
        except ValueError as e:
            if "同名" in str(e) and messagebox.askyesno("覆盖确认", "同名文件已存在，覆盖吗？旧版会保留到版本历史。"):
                self.set_status(f"已覆盖上传：{self.drive.upload(src, self.cwd, overwrite=True)}")
            else:
                messagebox.showerror("上传失败", str(e))
        self.refresh()

    def mkdir(self):
        name = simpledialog.askstring("新建文件夹", "名称:")
        if name:
            try:
                self.drive.mkdir(f"{self.cwd}/{name}" if self.cwd else name)
                self.refresh(); self.set_status("文件夹已创建")
            except Exception as e:
                messagebox.showerror("创建失败", str(e))

    def download(self):
        item = self.selected()
        if not item or item["is_dir"]:
            messagebox.showinfo("提示", "先选择一个文件"); return
        dest = filedialog.askdirectory(title="下载到哪个文件夹")
        if dest:
            self.set_status(f"已下载到：{self.drive.download(item['path'], dest)}")

    def rename(self):
        item = self.selected()
        if not item: return
        name = simpledialog.askstring("重命名", "新名称:", initialvalue=item["name"])
        if name:
            try:
                self.drive.rename(item["path"], name); self.refresh()
            except Exception as e:
                messagebox.showerror("重命名失败", str(e))

    def delete(self):
        item = self.selected()
        if not item: return
        if messagebox.askyesno("确认删除", f"把「{item['name']}」移入回收站吗？可恢复。"):
            self.drive.delete(item["path"]); self.refresh()
            self.set_status("已移入回收站")

    def trash(self):
        items = self.drive.list_trash()
        if not items:
            messagebox.showinfo("回收站", "回收站是空的"); return
        listing = "\n".join(f"{i['id']}  {i['original_path']}" for i in items)
        tid = simpledialog.askstring("回收站", f"{listing}\n\n输入要恢复的 id（清空请输入 CLEAR）:")
        if not tid: return
        try:
            if tid == "CLEAR":
                if messagebox.askyesno("确认清空", "清空回收站后不可恢复，确定吗？"):
                    self.set_status(f"已清空 {self.drive.empty_trash(confirm=True)} 项")
            else:
                self.set_status(f"已恢复：{self.drive.restore_trash(tid.strip())}")
            self.refresh()
        except Exception as e:
            messagebox.showerror("操作失败", str(e))

    def share(self):
        item = self.selected()
        if not item or item["is_dir"]:
            messagebox.showinfo("提示", "先选择一个文件"); return
        password = simpledialog.askstring(
            "提取码（可选）", "设置提取码（留空=不设）:", show="*")
        max_dl = simpledialog.askinteger(
            "下载次数上限", "最多下载几次（0=不限）:", initialvalue=0, minvalue=0)
        s = self.drive.create_share(item["path"], expires_hours=24,
                                    password=password or None,
                                    max_downloads=max_dl or 0)
        messagebox.showinfo("分享记录已生成",
                            f"token: {s['token']}\n有效期 24 小时，只读"
                            + ("，带提取码（访问加 ?code=提取码）" if password else "")
                            + (f"，最多下载 {max_dl} 次" if max_dl else "") + "。\n"
                            "注意：需开启局域网 HTTP 后，局域网内访问 /s/<token> 才能下载；"
                            "未开启时这只是一条记录。")

    def search(self):
        kw = simpledialog.askstring("搜索", "文件名关键词:")
        if kw:
            hits = self.drive.search(kw)
            messagebox.showinfo("搜索结果",
                                "\n".join(h["path"] for h in hits) or "没有找到")

    def toggle_star(self):
        item = self.selected()
        if not item: return
        starred = self.drive.toggle_starred(item["path"])
        self.refresh()
        self.set_status(("已收藏：" if starred else "已取消收藏：") + item["path"])

    def favorites(self):
        items = self.drive.list_favorites()
        messagebox.showinfo("收藏", "\n".join(
            ("⭐ " if i["exists"] else "（已失效）") + i["path"] for i in items)
            or "还没有收藏，选中文件点「收藏/取消收藏」")

    def activity(self):
        rows = self.drive.list_activity(30)
        messagebox.showinfo("最近活动", "\n".join(
            f"{r['action']}  {r['path']}" for r in rows) or "暂无活动记录")

    def storage_report(self):
        dups = self.drive.find_duplicates()
        big = self.drive.largest_files(10)
        lines = ["【大文件 Top10】"] + [f"{b['size']} 字节  {b['path']}" for b in big]
        lines += ["", "【同内容重复组（只报告，删除请走回收站）】"]
        lines += [f"每份 {g['size']} 字节，可回收约 {g['wasted_bytes']} 字节："
                  + "、".join(g["paths"]) for g in dups] or ["没有重复文件"]
        messagebox.showinfo("存储分析", "\n".join(lines))

    def copy_item(self):
        item = self.selected()
        if not item: return
        dest = simpledialog.askstring("复制到", "目标目录（网盘内相对路径，留空=根目录）:",
                                      initialvalue=self.cwd)
        if dest is None: return
        try:
            self.set_status(f"已复制：{self.drive.copy(item['path'], dest)}")
            self.refresh()
        except Exception as e:
            messagebox.showerror("复制失败", str(e))

    def export_zip(self):
        item = self.selected()
        if not item:
            messagebox.showinfo("提示", "先选择一个文件或文件夹"); return
        dest = filedialog.asksaveasfilename(title="打包导出为 ZIP",
                                            defaultextension=".zip",
                                            initialfile=item["name"] + ".zip")
        if dest:
            try:
                r = self.drive.export_zip([item["path"]], dest)
                self.set_status(f"已打包 {r['file_count']} 个文件到 {r['dest']}")
            except Exception as e:
                messagebox.showerror("打包失败", str(e))

    def content_search(self):
        kw = simpledialog.askstring("内容搜索", "文本内容关键词（只查文本类文件）:")
        if kw:
            hits = self.drive.search_content(kw)
            messagebox.showinfo("内容搜索结果", "\n".join(
                f"{h['path']}：{h['snippet']}" for h in hits) or "没有找到")

    def prune_versions_staggered(self):
        # 全库默认策略（无超龄/最小保留参数，参数版走 CLI）：先预览再确认
        try:
            report = self.drive.prune_versions_staggered(all_files=True)
            sm = report["summary"]
            if not sm["eligible_count"]:
                messagebox.showinfo(
                    "版本稀疏清理",
                    f"版本链 {sm['file_count']} 条、版本 {sm['version_count']} 份，"
                    "按分级稀疏保留（每窗口留最新、每文件最新2份保底）"
                    "没有可删的版本。")
                return
            lines = [f"{f['path']}：将删 {f['eligible_count']} 份/"
                     f"{f['eligible_bytes']} 字节"
                     for f in report["files"] if f["eligible_count"]]
            if not messagebox.askyesno(
                    "确认版本稀疏清理",
                    "按分级稀疏保留（首1秒→30天后逐档每窗口留最新1个，"
                    "每文件最新2份保底，解析不了/未来时间戳不删）将删除：\n"
                    + "\n".join(lines)
                    + f"\n共 {sm['eligible_count']} 份，释放 "
                      f"{sm['eligible_bytes']} 字节。删除不可恢复，确定吗？"):
                self.set_status("已取消版本稀疏清理（未删除）")
                return
            done = self.drive.prune_versions_staggered(all_files=True,
                                                       confirm=True)
            dsm = done["summary"]
            self.set_status(f"版本稀疏清理完成：删 {dsm['deleted_count']} 份，"
                            f"释放 {dsm['deleted_bytes']} 字节")
            self.refresh()
        except Exception as e:
            messagebox.showerror("操作失败", str(e))

    def toggle_server(self):
        if self.drive.server_running:
            self.drive.stop_server(); self.set_status("局域网 HTTP 服务已关闭")
            return
        if not messagebox.askyesno("安全提示", Drive.SERVER_WARNING + "\n\n确定开启吗？"):
            return
        port = self.drive.start_server(port=8765)
        self.set_status(f"HTTP 只读服务已开启：http://<本机局域网IP>:{port}/（用完记得关闭）")

    def on_close(self):
        self.drive.stop_server(); self.destroy()


def run_gui(data_dir=None):
    App(data_dir).mainloop()
    return 0
