"""端到端验证相对路径、递归落盘、覆盖盘点和升级保护。"""
import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


class GrammarTreeTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.scripts = self.root / "skills/english-grammar/scripts"
        shutil.copytree(Path(__file__).resolve().parents[1] / "scripts", self.scripts)
        self.domain = self.make_domain("从句")
        self.refresh_root_index()
        self.topic = self.domain / "状语从句"

    def make_domain(self, name):
        folder = self.root / "grammar" / name
        folder.mkdir(parents=True)
        (folder / "目录.md").write_text(
            f"# {name} · 目录\n\n## 主题\n\n| 主题 | 状态 | 篇数 | 落点 |\n"
            "| --- | --- | --- | --- |\n\n## 范围\n\n保留这段说明。\n", encoding="utf-8")
        if hasattr(self, "root"):
            self.refresh_root_index()
        return folder

    def refresh_root_index(self):
        domains = sorted(p.name for p in (self.root / "grammar").iterdir()
                         if p.is_dir() and (p / "目录.md").is_file())
        lines = ["# grammar · 目录", "", "## 分类", ""]
        lines += [f"- [{name}](grammar/{name}/目录.md) — {name} 的入口。\n" for name in domains]
        (self.root / "grammar" / "目录.md").write_text("\n".join(lines), encoding="utf-8")

    def cli(self, *args, plan=None, ok=True):
        script = "scaffold.py" if plan is not None else "outline.py"
        stdin = json.dumps(plan, ensure_ascii=False) if plan is not None else None
        result = subprocess.run(
            [sys.executable, "-B", str(self.scripts / script), *args],
            input=stdin, cwd=self.root, capture_output=True, text=True)
        output = result.stdout + result.stderr
        self.assertNotIn("Traceback", output)
        self.assertEqual(result.returncode == 0, ok, output)
        return output

    @staticmethod
    def tasks():
        return {"中阶": {"比较": "在两个语境里比较写法。"},
                "入门": {"造句": "根据给定语境补全句子。"}}

    @staticmethod
    def full(title):
        return (f"# {title}\n\n> 学什么：读完能判断该用哪种形式，并说清依据。\n\n"
                "## 判断\n\nI was reading. 我当时在看书。\n\n"
                "## 练习\n\n改写。\n\n## 参考答案\n\nI was writing.\n\n"
                "## 参考资料\n\n未核实，测试用。\n")

    def branch(self):
        return {"子主题": {
            "时间": {"范围": "根据时间关系判断。", "目录": {"子主题": {
                "同时": {"范围": "核对同时发生的动作。", "目录": self.tasks()},
                "先后": {"范围": "根据先后顺序判断。", "目录": self.tasks()},
            }}},
            "条件": {"范围": "根据条件组织表述。", "目录": self.tasks()},
        }}

    def register(self, path, ok=True):
        return self.cli("register", "--domain", path.relative_to(self.root).parts[1],
                        "--theme", "状语从句", "--path", str(path.relative_to(self.root)), ok=ok)

    def register_after(self, path, theme, after, ok=True):
        return self.cli("register", "--domain", "从句", "--theme", theme,
                        "--path", str(path.relative_to(self.root)), "--after", after, ok=ok)

    def build(self):
        self.cli("--domain", "从句", "--theme", "状语从句", plan=self.branch())
        self.register(self.topic / "目录.md")

    def snapshot(self):
        return {p: p.read_bytes() for p in self.root.rglob("*.md")}

    def test_recursive_order_sync_and_read_only_audit(self):
        self.build()
        original = self.snapshot()
        self.assertEqual(len(original), 13)  # 根引导、分类表、两层导航、三个分档目录、六篇占位
        self.cli("check")
        result = self.cli("audit", "--domain", "从句", "--theme", "状语从句/时间")
        self.assertIn("共 4 篇，正文 0 篇，占位 4 篇", result)
        self.assertIn("时间/先后", result)
        self.assertIn("共 6 篇", self.cli("audit", "--all"))
        self.assertEqual(original, self.snapshot())
        entry = self.topic / "时间/同时/造句.md"
        status = self.cli("status")
        self.assertIn("建议下一篇：grammar/从句/状语从句/时间/同时/造句.md", status)
        entry.write_text(self.full("造句"), encoding="utf-8")
        self.cli("check", ok=False)
        self.cli("sync", "--domain", "从句")
        self.cli("check")
        table = (self.domain / "目录.md").read_text()
        self.assertIn("🚧 在建 | 6 子篇（1 篇已成文）", table)
        self.assertIn("保留这段说明", table)
        self.assertIn("建议下一篇：grammar/从句/状语从句/时间/同时/比较.md", self.cli("status"))
        for path in self.topic.rglob("*.md"):
            if path.name != "目录.md":
                path.write_text(self.full(path.stem), encoding="utf-8")
        self.cli("sync", "--domain", "从句")
        self.assertIn("✅ 已成文 | 6 子篇", (self.domain / "目录.md").read_text())
        self.assertIn("已登记笔记均已成文", self.cli("status"))

    def test_invalid_or_repeated_plan_does_not_write(self):
        malformed = self.branch()
        malformed["子主题"]["条件"]["目录"] = {"入门": {"单项": "一个任务。"}}
        for plan in (malformed, {"子主题": {}, **self.tasks()}, {"中阶": {"误用": "改写。"}},
                     {"入门": {"同名": "造句。"}, "原理": {"同名": "推导。"}},
                     {"入门": {"../另篇": "越界。", "造句": "造句。"}}):
            self.cli("--domain", "从句", "--theme", "状语从句", plan=plan, ok=False)
            self.assertFalse(self.topic.exists())
        self.build()
        original = self.snapshot()
        self.cli("--domain", "从句", "--theme", "状语从句", plan=self.branch(), ok=False)
        self.register(self.topic / "目录.md")
        self.assertEqual(original, self.snapshot())

    def test_drift_missing_files_and_unregistered_articles(self):
        self.build()
        entry = self.topic / "时间/同时/造句.md"
        entry.write_text("# 造句\n\n另一个任务。\n")
        self.assertIn("占位范围", self.cli("check", ok=False))
        self.cli("sync", "--domain", "从句", ok=False)
        entry.unlink()
        self.cli("audit", "--all", ok=False)
        self.cli("status", ok=False)
        entry.write_text(self.full("造句"))
        (self.domain / "新篇.md").write_text("# 新篇\n\n写一句话。\n")
        self.cli("sync", "--domain", "从句", ok=False)

    def test_body_and_link_validation(self):
        name = self.domain / "状语从句.md"
        for text in ("# 错\n\n待补", "# 错\n\n## 正文\n\n说明。", "# 错\n\n## 参考资料\n\n未核实",
                     self.full("错") + "\n## 多余\n", self.full("错") + "\n### 多余\n",
                     self.full("错") + "\n```\n",
                     self.full("错") + "\n普通说明，不是来源。\n"):
            name.write_text(text)
            self.register(name, ok=False)
        name.write_text(self.full("状语从句"))
        self.register(name)
        self.cli("check")
        name.write_text(self.full("状语从句") + "\n[缺页](grammar/从句/缺页.md)\n")
        self.assertIn("死链", self.cli("check", ok=False))

    def test_root_index_is_required_and_validated(self):
        (self.root / "grammar" / "目录.md").unlink()
        self.assertIn("缺少根引导目录", self.cli("check", ok=False))
        (self.root / "grammar" / "目录.md").write_text(
            "# 错误入口\n\n## 分类\n\n- [从句](grammar/从句/目录.md) — 从句入口。\n",
            encoding="utf-8")
        self.assertIn("grammar · 目录", self.cli("check", ok=False))

    def test_quality_hints_accept_common_answer_heading(self):
        note = self.domain / "状语从句.md"
        note.write_text(
            "# 状语从句\n\n> 学什么：读完能判断该用哪种形式，并说清依据。\n\n"
            "## 判断\n\nI stayed because it rained. 我因为下雨留下。\n\n"
            "## 练习任务\n\n改写句子。\n\n## 参考解答\n\nI stayed because it rained.\n\n"
            "## 参考资料\n\n未核实，测试用。\n", encoding="utf-8")
        self.register(note)
        output = self.cli("check")
        self.assertNotIn("核对是否有独立练习", output)
        self.assertNotIn("核对是否有答案和理由", output)

    def test_opening_line_required_single_and_bounded(self):
        """开头一行「> 学什么：…」是硬校验：缺了、超长、多行都报错。"""
        note = self.domain / "状语从句.md"
        head = "# 状语从句\n\n"
        body = ("## 判断\n\nI was reading. 我当时在看书。\n\n"
                "## 练习\n\n改写。\n\n## 参考答案\n\nI was writing.\n\n"
                "## 参考资料\n\n未核实，测试用。\n")
        good = "> 学什么：读完能判断该用哪种形式。\n\n"
        note.write_text(head + good + body, encoding="utf-8")
        self.register(note)
        for intro, problem in (("", "开头缺一行"),
                               ("> 学什么：" + "很" * 41 + "\n\n", "上限 40 字"),
                               ("> 学什么：读完能判断。\n\n> 再补一行\n\n", "只能一行")):
            note.write_text(head + intro + body, encoding="utf-8")
            self.assertIn(problem, self.cli("check", ok=False))
        note.write_text(head + good + body, encoding="utf-8")
        self.cli("check")

    def test_table_hint_counts_articles_without_tables(self):
        """没有表格的成文只汇总成一条提示，补上管道表后提示消失。"""
        note = self.domain / "状语从句.md"
        note.write_text(self.full("状语从句"), encoding="utf-8")
        self.register(note)
        self.assertIn("1 篇成文正文没有表格", self.cli("check"))
        table = "| 形式 | 说明 |\n| --- | --- |\n| **was reading** | 过去进行 |\n\n"
        note.write_text(self.full("状语从句").replace("## 判断\n\n", "## 判断\n\n" + table),
                        encoding="utf-8")
        self.assertNotIn("没有表格", self.cli("check"))

    def test_figure_only_plain_text(self):
        """正文的图只能是纯文本图：mermaid 围栏和 Markdown 图片都报错。"""
        note = self.domain / "状语从句.md"
        note.write_text(self.full("状语从句"), encoding="utf-8")
        self.register(note)
        plain = "```text\nI was reading | at six\n```\n\n"
        note.write_text(self.full("状语从句").replace("## 判断\n\n", "## 判断\n\n" + plain),
                        encoding="utf-8")
        self.cli("check")
        for block, problem in (("```mermaid\ngraph TD\n```\n\n", "非纯文本图"),
                               ("![主语](grammar/x.png)\n\n", "不能贴图片")):
            note.write_text(self.full("状语从句").replace("## 判断\n\n", "## 判断\n\n" + block),
                            encoding="utf-8")
            self.assertIn(problem, self.cli("check", ok=False))

    def test_figure_width_bounded(self):
        """图一行超过 60 格会折行，折了标签就压不住词：报提示，拆短后消失。"""
        note = self.domain / "状语从句.md"
        wide = "```text\n" + "x" * 61 + "\n```\n\n"
        note.write_text(self.full("状语从句").replace("## 判断\n\n", "## 判断\n\n" + wide),
                        encoding="utf-8")
        self.register(note)
        self.assertIn("纯文本图有一行宽 61 格", self.cli("check"))
        narrow = "```text\n" + "x" * 60 + "\n```\n\n"
        note.write_text(self.full("状语从句").replace("## 判断\n\n", "## 判断\n\n" + narrow),
                        encoding="utf-8")
        self.assertNotIn("纯文本图有一行", self.cli("check"))

    def test_icon_rules_follow_position_and_one_job(self):
        """图标自选，但只放标题行首、例句行首或格首；一枚不兼职，用满四种要图例。"""
        note = self.domain / "状语从句.md"
        body = self.full("状语从句")
        head = "> 学什么：读完能判断该用哪种形式，并说清依据。\n"
        note.write_text(body, encoding="utf-8")
        self.register(note)
        note.write_text(body.replace("# 状语从句", "# 状语从句 🧩"), encoding="utf-8")
        self.assertIn("H1", self.cli("check", ok=False))
        note.write_text(body.replace("I was reading.", "I ❌ was reading."), encoding="utf-8")
        self.assertIn("行首", self.cli("check", ok=False))
        note.write_text(body.replace("## 判断", "## 🧩 判断")
                        .replace("I was reading.", "🧩 记住这一句。"), encoding="utf-8")
        self.assertIn("只担一件事", self.cli("check", ok=False))
        many = (body.replace("## 判断", "## 🧩 判断")
                .replace("I was reading.", "🎯 判据一。\n\n📌 记住这句。\n\n⚠️ 有边界。"
                         "\n\n❌ **I was not reading.**\n\n✅ **I read.**"))
        note.write_text(many, encoding="utf-8")
        self.assertIn("没写图例", self.cli("check"))
        legend = "> 图标：🧩 判据 · 📌 记住 · ⚠️ 边界 · ❌ 错法\n"
        note.write_text(many.replace(head, head + "\n" + legend, 1), encoding="utf-8")
        self.assertNotIn("没写图例", self.cli("check"))

    def test_register_after_anchor_keeps_learning_order(self):
        """`--after` 把新行插到指定主题之后，保持学习顺序而不是一律追加到表末。"""
        self.build()
        a = self.domain / "时间关系.md"
        b = self.domain / "条件关系.md"
        a.write_text("# 时间关系\n\n根据时间关系选择连接方式。\n", encoding="utf-8")
        b.write_text("# 条件关系\n\n根据条件组织表达。\n", encoding="utf-8")
        self.cli("register", "--domain", "从句", "--theme", "时间关系",
                 "--path", str(a.relative_to(self.root)))
        self.register_after(b, "条件关系", "状语从句")
        names = [line.split("|")[1].strip() for line in
                 (self.domain / "目录.md").read_text(encoding="utf-8").splitlines()
                 if line.startswith("|") and not line.startswith(("| 主题", "| ---"))]
        self.assertEqual(names, ["状语从句", "条件关系", "时间关系"])

    def test_register_after_missing_anchor_fails(self):
        """锚点主题不存在：不猜位置、不写入，直接报错。"""
        self.build()
        a = self.domain / "时间关系.md"
        a.write_text("# 时间关系\n\n根据时间关系选择连接方式。\n", encoding="utf-8")
        self.register_after(a, "时间关系", "不存在", ok=False)
        self.assertNotIn("时间关系", (self.domain / "目录.md").read_text(encoding="utf-8"))

    def test_promote_only_after_preserving_original(self):
        single = self.domain / "状语从句.md"
        single.write_text(self.full("造句"))
        self.register(single)
        self.cli("--domain", "从句", "--theme", "状语从句", plan=self.tasks(), ok=False)
        self.cli("--domain", "从句", "--theme", "临时主题", plan=self.tasks())
        (self.domain / "临时主题").rename(self.topic)
        target = self.topic / "目录.md"
        target.write_text(target.read_text().replace("临时主题", "状语从句"))
        before = self.snapshot()
        self.assertIn("原正文", self.register(target, ok=False))
        self.assertEqual(before, self.snapshot())
        shutil.copyfile(single, self.topic / "造句.md")
        self.register(target)
        self.assertEqual(single.read_bytes(), (self.topic / "造句.md").read_bytes())
        single.unlink()
        self.cli("check")

    def test_cross_domain_overlap_and_deregister(self):
        for directory in (self.domain, self.make_domain("句法")):
            path = directory / "状语从句.md"
            path.write_text("# 状语从句\n\n根据事件先后写出主句和从句。\n")
            self.register(path)
        self.assertIn("跨分类", self.cli("audit", "--all"))
        self.cli("deregister", "--domain", "句法", "--theme", "状语从句")
        self.assertTrue(path.exists())
        self.cli("check", "--domain", "句法", ok=False)
        self.cli("check", "--domain", "从句")

    def test_unsafe_locations_rejected(self):
        original = self.snapshot()
        self.cli("sync", "--domain", "../notes", ok=False)
        self.cli("register", "--domain", "从句", "--theme", "越界",
                 "--path", "grammar/从句/../从句/目录.md", ok=False)
        (self.domain / "捷径").symlink_to(self.root, target_is_directory=True)
        self.cli("sync", "--domain", "从句", ok=False)
        self.assertEqual(original, self.snapshot())

    def test_sync_and_deregister_preserve_other_sections_and_link_label(self):
        note = self.domain / "状语从句.md"
        note.write_text("# 状语从句\n\n按时间线造句。\n")
        self.register(note)
        index = self.domain / "目录.md"
        text = index.read_text().replace("[状语从句]", "[先读本篇]").replace(".md) |", ".md) 示例 |")
        row = next(line for line in text.splitlines() if line.startswith("| 状语从句"))
        index.write_text(text + row + "\n")
        note.write_text(self.full("状语从句"))
        self.cli("sync", "--domain", "从句")
        updated = index.read_text()
        self.assertTrue(updated.endswith(row + "\n"))
        self.assertEqual(updated.count("[先读本篇]"), 2)
        self.assertIn("✅ 已成文 | 1 | [先读本篇](grammar/从句/状语从句.md) 示例 |", updated)
        self.cli("deregister", "--domain", "从句", "--theme", "状语从句")
        self.assertTrue(index.read_text().endswith(row + "\n"))
        self.assertIn("保留这段说明", index.read_text())

    def test_navigation_cannot_mix_levels_or_select_an_empty_entry(self):
        self.build()
        leaf = self.topic / "条件/目录.md"
        text = leaf.read_text()
        leaf.write_text(text.replace("## 入门", "入口：[造句](grammar/从句/状语从句/条件/造句.md)\n\n## 入门"))
        self.assertIn("显式入口", self.cli("check", ok=False))
        leaf.write_text(text)
        parent = self.topic / "目录.md"
        parent.write_text(parent.read_text() + "\n## 原理\n")
        self.assertIn("混入", self.cli("check", ok=False))
