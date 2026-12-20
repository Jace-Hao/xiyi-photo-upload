# -*- coding: utf-8 -*-
"""
tests/test_upload_history.py
============================
upload_history.py 回归测试：验证「条码 + 照片数量」联合判定逻辑。

设计约束：
  · 仅用标准库 unittest / tempfile，无第三方依赖；
  · 所有 CSV fixture 写入临时目录，不污染真实的 输出结果/ 目录；
  · 不读取/修改 config.json，不修改任何生产代码；
  · 可重复运行（每个用例自建/自清临时目录）。

运行方式（在项目根目录）：
    py -3 -m unittest discover -s tests -p "test_*.py" -v
或：
    python -m unittest discover -s tests -p "test_*.py" -v
"""
import ast
import csv
import dataclasses
import os
import py_compile
import sys
import tempfile
import unittest
from unittest import mock

# 保证无论从项目根还是从 tests/ 目录启动，都能导入被测模块
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import upload_history  # noqa: E402
from csv_import import TaskRecord  # noqa: E402

# automation.py 依赖 GUI 库；能导入才做动态端到端验证，否则退化为静态验证并跳过
try:  # noqa: E402
    import automation
    _AUTOMATION_IMPORT_ERROR = None
except Exception as exc:  # pragma: no cover - 仅在缺依赖的环境触发
    automation = None
    _AUTOMATION_IMPORT_ERROR = exc

# 与真实「执行结果_*.csv」一致的注释行 + 表头
HEADER_LINES = [
    "# 洗衣管家 - 照片批量上传助手 v1.0 执行结果",
    "# 导出时间：2026-09-18 17:31:19",
    "# 合计：3 条，成功 1，失败 1，跳过 1",
    "序号,条码,文件夹位置,文件数,结果,耗时(秒),备注",
]


def write_result_csv(directory, filename, rows, bom=True, with_header=True):
    """在 directory 下写一个执行结果 CSV。rows 为七列列表的序列。"""
    path = os.path.join(directory, filename)
    with open(path, "w", encoding=("utf-8-sig" if bom else "utf-8"), newline="") as f:
        if with_header:
            for line in HEADER_LINES:
                f.write(line + "\n")
        writer = csv.writer(f)
        for data in rows:
            writer.writerow(data)
    return path


def result_row(index, barcode, count, status, folder="E:\\p", duration="1.0", note=""):
    """构造一行执行结果：序号/条码/文件夹位置/文件数/结果/耗时/备注。"""
    return [index, barcode, folder, count, status, duration, note]


def make_task(barcode, file_count, status="待执行", note=""):
    """构造一条本次导入的 TaskRecord。"""
    return TaskRecord(index=1, barcode=barcode, folder="E:\\p",
                      folder_exists=True, file_count=file_count,
                      status=status, note=note)


class TestParseCount(unittest.TestCase):
    """_parse_count：非负整数解析。"""

    def test_integer_float_and_whitespace_strings(self):
        # Arrange / Act / Assert：兼容 "3" 与 "3.0"，并 strip 空白
        cases = {"3": 3, "3.0": 3, "  5  ": 5, "0": 0, "12": 12}
        for cell, expected in cases.items():
            with self.subTest(cell=cell):
                self.assertEqual(upload_history._parse_count(cell), expected)

    def test_invalid_and_negative_return_none(self):
        for cell in ("", None, "   ", "-", "abc", "-1", "-3.0"):
            with self.subTest(cell=cell):
                self.assertIsNone(upload_history._parse_count(cell))


class TestLoadUploadedBarcodes(unittest.TestCase):
    """load_uploaded_barcodes：历史结果 CSV 扫描。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_01_basic_success_count_loaded(self):
        # A=3 成功 → history["A"]==3，files==1
        write_result_csv(self.dir, "执行结果_20260918_173119.csv",
                         [result_row(1, "A", "3", "成功")])
        history, files = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("A"), 3)
        self.assertEqual(files, 1)

    def test_02_latest_success_overrides_earlier(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "A", "3", "成功")])
        write_result_csv(self.dir, "执行结果_20260919_010000.csv",
                         [result_row(1, "A", "4", "成功")])
        history, files = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("A"), 4)  # 后写覆盖先写
        self.assertEqual(files, 2)

    def test_03_only_success_status_counted(self):
        # 成功(3) 在前，失败(5)/跳过(9)/已上传(11) 在后：
        # 若实现错误地统计所有状态，最终会变成 11；正确实现必须仍为 3。
        write_result_csv(self.dir, "执行结果_20260918_010000.csv", [
            result_row(1, "A", "3", "成功"),
            result_row(2, "A", "5", "失败"),
            result_row(3, "A", "9", "跳过"),
            result_row(4, "A", "11", "已上传"),
            # 只有非成功状态的条码不应进入 history
            result_row(5, "ONLYFAIL", "7", "失败"),
            result_row(6, "ONLYSKIP", "8", "跳过"),
        ])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("A"), 3)
        self.assertNotIn("ONLYFAIL", history)
        self.assertNotIn("ONLYSKIP", history)

    def test_04_leading_zeros_preserved(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "00123", "3", "成功")])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertIn("00123", history)
        self.assertEqual(history["00123"], 3)
        self.assertNotIn(123, history)  # 不可转成 int 丢掉前导零

    def test_05_invalid_counts_none_or_row_skipped(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv", [
            result_row(1, "A", "-", "成功"),      # 无法解析 → None
            result_row(2, "B", "abc", "成功"),    # 无法解析 → None
            result_row(3, "C", "-1", "成功"),     # 负数 → None
            ["4", "D999", "E:\\p"],              # 列数不足 → 跳过整行
        ])
        history, files = upload_history.load_uploaded_barcodes(self.dir)
        for barcode in ("A", "B", "C"):
            with self.subTest(barcode=barcode):
                self.assertIn(barcode, history)
                self.assertIsNone(history[barcode])
        self.assertNotIn("D999", history)  # 非法短行被跳过，不崩溃
        self.assertEqual(files, 1)

    def test_06_corrupt_csv_skipped_and_missing_dir(self):
        # 目录不存在 → 空结果，不崩溃
        missing = os.path.join(self.dir, "no_such_dir")
        self.assertEqual(upload_history.load_uploaded_barcodes(missing), ({}, 0))
        self.assertEqual(upload_history.load_uploaded_barcodes(""), ({}, 0))

        # 编码损坏的文件 + 正常文件：坏文件被跳过，好文件仍被读取
        with open(os.path.join(self.dir, "执行结果_20260918_000000.csv"), "wb") as fb:
            fb.write(b"\xff\xfe\x00\x80\x81\xffinvalid-encoding")
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "A", "7", "成功")])
        history, files = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("A"), 7)
        self.assertEqual(files, 1)  # 只有 1 份成功读取

    def test_07_utf8_sig_bom_header(self):
        write_result_csv(self.dir, "执行结果_20260920_151534.csv",
                         [result_row(1, "BOM001", "6", "成功")], bom=True)
        history, files = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("BOM001"), 6)
        self.assertEqual(files, 1)


class TestMatchTasks(unittest.TestCase):
    """match_tasks：按条码 + 数量联合判定。"""

    def test_08_hit_equal_count_marked_uploaded(self):
        task = make_task("A", 3)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": 3})
        self.assertEqual((uploaded, mismatch), (1, 0))
        self.assertEqual(task.status, "已上传")
        self.assertIn("历史已上传", task.note)

    def test_09_hit_mismatch_stays_pending_with_second_upload_tip(self):
        task = make_task("A", 4)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": 3})
        self.assertEqual((uploaded, mismatch), (0, 1))
        self.assertEqual(task.status, "待执行")
        self.assertIn("二次上传", task.note)

    def test_10_history_count_none_treated_as_mismatch(self):
        task = make_task("A", 3)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": None})
        self.assertEqual((uploaded, mismatch), (0, 1))
        self.assertEqual(task.status, "待执行")
        self.assertIn("二次上传", task.note)
        self.assertIn("未知", task.note)

    def test_11_no_history_record_untouched(self):
        task = make_task("A", 3)
        uploaded, mismatch = upload_history.match_tasks([task], {})
        self.assertEqual((uploaded, mismatch), (0, 0))
        self.assertEqual(task.status, "待执行")
        self.assertEqual(task.note, "")

    def test_12_existing_statuses_not_overwritten(self):
        for status in ("成功", "失败", "跳过", "进行中", "已上传"):
            with self.subTest(status=status):
                task = make_task("A", 3, status=status)
                before_note = task.note
                uploaded, mismatch = upload_history.match_tasks([task], {"A": 3})
                self.assertEqual((uploaded, mismatch), (0, 0))
                self.assertEqual(task.status, status)
                self.assertEqual(task.note, before_note)

    def test_13_negative_file_count_not_false_skipped(self):
        # 文件夹不存在 → file_count=-1；即便历史里出现同值也不得判为一致
        task = make_task("A", -1)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": -1})
        self.assertEqual((uploaded, mismatch), (0, 1))
        self.assertEqual(task.status, "待执行")

        # 现实场景：历史 3 张、本次文件夹不存在(-1) → 不可跳过
        task2 = make_task("B", -1)
        uploaded, mismatch = upload_history.match_tasks([task2], {"B": 3})
        self.assertEqual((uploaded, mismatch), (0, 1))
        self.assertEqual(task2.status, "待执行")

    def test_13b_note_append_preserves_existing_text(self):
        task = make_task("A", 4, note="原备注")
        upload_history.match_tasks([task], {"A": 3})
        self.assertTrue(task.note.startswith("原备注"))
        self.assertIn("二次上传", task.note)


class TestLatestStrategyScenario(unittest.TestCase):
    """验证取数策略：先传 N → 补传到 M → 清单改回 N 时必须重传。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def _seed_n_then_m(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "A", "3", "成功")])  # 先传 3 张
        write_result_csv(self.dir, "执行结果_20260919_010000.csv",
                         [result_row(1, "A", "5", "成功")])  # 后补传到 5 张
        return upload_history.load_uploaded_barcodes(self.dir)

    def test_n_to_m_back_to_n_forces_reupload(self):
        history, _ = self._seed_n_then_m()
        self.assertEqual(history.get("A"), 5)  # 取最近一次成功记录
        task = make_task("A", 3)               # 清单改回 3 张
        uploaded, mismatch = upload_history.match_tasks([task], history)
        self.assertEqual((uploaded, mismatch), (0, 1),
                         "云端已是 5 张，清单改回 3 张必须重传，不可误判已上传")
        self.assertEqual(task.status, "待执行")
        self.assertIn("二次上传", task.note)

    def test_current_matches_latest_success_can_skip(self):
        history, _ = self._seed_n_then_m()
        task = make_task("A", 5)               # 与最近一次成功数量一致
        uploaded, mismatch = upload_history.match_tasks([task], history)
        self.assertEqual((uploaded, mismatch), (1, 0))
        self.assertEqual(task.status, "已上传")


class TestStaticIntegration(unittest.TestCase):
    """静态检查：编译、导入签名、调用点解包、循环导入。"""

    @staticmethod
    def _source(name):
        path = os.path.join(_PROJECT_ROOT, name)
        with open(path, encoding="utf-8") as f:
            return path, f.read()

    def test_14_py_compile_three_modules(self):
        for name in ("upload_history.py", "main.py", "csv_import.py"):
            with self.subTest(file=name), tempfile.TemporaryDirectory() as td:
                src = os.path.join(_PROJECT_ROOT, name)
                cfile = os.path.join(td, name + "c")
                py_compile.compile(src, cfile=cfile, doraise=True)
                self.assertTrue(os.path.isfile(cfile))

    def test_15_main_import_and_unique_unpack_callsites(self):
        _, source = self._source("main.py")
        tree = ast.parse(source, filename="main.py")

        # 第 50 行的 import 仍有效
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "upload_history":
                imported.update(alias.name for alias in node.names)
        self.assertIn("load_uploaded_barcodes", imported)
        self.assertIn("match_tasks", imported)

        # 每个函数仅有一个调用点
        call_counts = {"load_uploaded_barcodes": 0, "match_tasks": 0}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id in call_counts):
                call_counts[node.func.id] += 1
        self.assertEqual(call_counts["load_uploaded_barcodes"], 1)
        self.assertEqual(call_counts["match_tasks"], 1)

        # 唯一调用点都以二元组解包接收两个返回值
        unpacks = []
        for node in ast.walk(tree):
            if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Name)
                    and node.value.func.id in call_counts):
                self.assertEqual(len(node.targets), 1)
                target = node.targets[0]
                self.assertIsInstance(target, (ast.Tuple, ast.List))
                self.assertEqual(len(target.elts), 2)
                unpacks.append(node.value.func.id)
        self.assertEqual(sorted(unpacks), ["load_uploaded_barcodes", "match_tasks"])

    def test_16_no_circular_import(self):
        # csv_import 不得反向导入 upload_history
        _, source = self._source("csv_import.py")
        tree = ast.parse(source, filename="csv_import.py")
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    self.assertNotIn("upload_history", alias.name)
            elif isinstance(node, ast.ImportFrom):
                self.assertNotEqual(node.module, "upload_history")

        # 正向依赖确实存在（upload_history -> csv_import）
        _, uh_source = self._source("upload_history.py")
        uh_tree = ast.parse(uh_source, filename="upload_history.py")
        self.assertTrue(any(
            isinstance(n, ast.ImportFrom) and n.module == "csv_import"
            for n in ast.walk(uh_tree)))


class TestForceUploadFlag(unittest.TestCase):
    """新增链路 A 组：match_tasks 与 force_upload 联动（必测 1-7）。"""

    def test_a01_equal_count_marked_uploaded_without_flag(self):
        task = make_task("A", 3)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": 3})
        self.assertEqual((uploaded, mismatch), (1, 0))
        self.assertEqual(task.status, "已上传")
        self.assertIs(task.force_upload, False)

    def test_a02_mismatch_sets_force_upload(self):
        task = make_task("A", 4)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": 3})
        self.assertEqual((uploaded, mismatch), (0, 1))
        self.assertEqual(task.status, "待执行")
        self.assertIs(task.force_upload, True)

    def test_a03_history_count_none_sets_force_upload(self):
        task = make_task("A", 3)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": None})
        self.assertEqual((uploaded, mismatch), (0, 1))
        self.assertEqual(task.status, "待执行")
        self.assertIs(task.force_upload, True)

    def test_a04_negative_current_count_sets_force_upload(self):
        # 历史为 3（非 -1），本次 -1 → 数量无效，必须走二次上传
        task = make_task("A", -1)
        uploaded, mismatch = upload_history.match_tasks([task], {"A": 3})
        self.assertEqual((uploaded, mismatch), (0, 1))
        self.assertIs(task.force_upload, True)

    def test_a05_no_history_keeps_default_false(self):
        task = make_task("A", 3)
        uploaded, mismatch = upload_history.match_tasks([task], {})
        self.assertEqual((uploaded, mismatch), (0, 0))
        self.assertIs(task.force_upload, False)

    def test_a06_existing_statuses_not_touched(self):
        # 即使命中历史且数量不一致，已有执行状态也不得被改写，flag 保持原值
        for status in ("成功", "失败", "跳过", "进行中", "已上传"):
            for preset in (False, True):
                with self.subTest(status=status, preset=preset):
                    task = make_task("A", 4, status=status)
                    task.force_upload = preset
                    uploaded, mismatch = upload_history.match_tasks([task], {"A": 3})
                    self.assertEqual((uploaded, mismatch), (0, 0))
                    self.assertEqual(task.status, status)
                    self.assertIs(task.force_upload, preset)

    def test_a07_legacy_construction_defaults_false(self):
        # 旧式位置构造（不传末位字段）与关键字构造均默认 False，签名未破坏
        legacy = TaskRecord(1, "A", "E:\\p", True, 3, "待执行", "", 1.5)
        self.assertIs(legacy.force_upload, False)
        keyword = TaskRecord(index=2, barcode="A", file_count=3)
        self.assertIs(keyword.force_upload, False)
        self.assertEqual(dataclasses.fields(TaskRecord)[-1].name, "force_upload")

    def test_a08_import_layer_full_chain(self):
        # 真实历史 CSV → load → match → flag 置位
        with tempfile.TemporaryDirectory() as directory:
            write_result_csv(directory, "执行结果_20260918_010000.csv",
                             [result_row(1, "A", "3", "成功")])
            history, _ = upload_history.load_uploaded_barcodes(directory)
            task = make_task("A", 4)
            self.assertEqual(upload_history.match_tasks([task], history), (0, 1))
            self.assertIs(task.force_upload, True)


class TestSkipIfExistsExpression(unittest.TestCase):
    """新增链路 B 组：直接求值 automation.py 生产源码中的表达式（8-10）。"""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(_PROJECT_ROOT, "automation.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        tree = ast.parse(source, filename="automation.py")
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "_run_one_cdp")
        assigns = [n for n in ast.walk(fn)
                   if isinstance(n, ast.Assign)
                   and any(isinstance(t, ast.Name) and t.id == "skip_if_exists"
                           for t in n.targets)]
        assert len(assigns) == 1, "skip_if_exists 定义数量异常"
        expression = ast.Expression(body=assigns[0].value)
        ast.fix_missing_locations(expression)
        cls.code = compile(expression, "automation.py:skip_if_exists", "eval")

    @staticmethod
    def _eval(cfg, force_upload):
        class _Self:
            pass
        self_obj = _Self()
        self_obj.cfg = cfg
        task = TaskRecord(force_upload=force_upload)
        # 求值的是生产源码里的真实表达式，而非测试里复刻的逻辑
        return eval(TestSkipIfExistsExpression.code, {},
                    {"self": self_obj, "task": task})

    def test_b08_force_true_config_true_not_skipped(self):
        cfg = {"options": {"skip_if_has_photos": True}}
        self.assertIs(self._eval(cfg, True), False)

    def test_b09_force_false_config_true_skipped(self):
        cfg = {"options": {"skip_if_has_photos": True}}
        self.assertIs(self._eval(cfg, False), True)

    def test_b10_config_false_never_skips(self):
        cfg = {"options": {"skip_if_has_photos": False}}
        self.assertIs(self._eval(cfg, True), False)
        self.assertIs(self._eval(cfg, False), False)

    def test_b10b_missing_config_key_defaults_to_true_but_flag_overrides(self):
        cfg = {"options": {}}
        self.assertIs(self._eval(cfg, False), True)
        self.assertIs(self._eval(cfg, True), False)


class TestExecutionChainStatic(unittest.TestCase):
    """新增链路 C 组静态验证：skip 分支结构与全库唯一性（11-12）。"""

    def setUp(self):
        path = os.path.join(_PROJECT_ROOT, "automation.py")
        with open(path, encoding="utf-8") as f:
            self.source = f.read()
        self.tree = ast.parse(self.source, filename="automation.py")
        self.fn = next(n for n in ast.walk(self.tree)
                       if isinstance(n, ast.FunctionDef)
                       and n.name == "_run_one_cdp")

    def _skip_if_nodes(self):
        return [n for n in ast.walk(self.fn)
                if isinstance(n, ast.If)
                and "skip_if_exists" in (ast.get_source_segment(self.source, n.test) or "")]

    def test_c11_skip_branches_both_consume_variable(self):
        segment = ast.get_source_segment(self.source, self.fn)
        self.assertIn('not getattr(task, "force_upload", False)', segment)
        skip_ifs = self._skip_if_nodes()
        self.assertEqual(len(skip_ifs), 2, "应有 dry / 正式两条受控 skip 分支")
        dry_nodes = [n for n in ast.walk(self.fn)
                     if isinstance(n, ast.If) and isinstance(n.test, ast.Name)
                     and n.test.id == "dry"]
        self.assertEqual(len(dry_nodes), 1)
        dry_ids = {id(n) for n in ast.walk(dry_nodes[0])}
        self.assertEqual(sum(1 for n in skip_ifs if id(n) in dry_ids), 1)
        self.assertEqual(sum(1 for n in skip_ifs if id(n) not in dry_ids), 1)

    def test_c12_single_definition_two_uses_no_third_skip_path(self):
        definitions = uses = 0
        for name in os.listdir(_PROJECT_ROOT):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(_PROJECT_ROOT, name), encoding="utf-8") as f:
                tree = ast.parse(f.read(), filename=name)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(
                        isinstance(t, ast.Name) and t.id == "skip_if_exists"
                        for t in node.targets):
                    definitions += 1
                if (isinstance(node, ast.Name) and node.id == "skip_if_exists"
                        and isinstance(node.ctx, ast.Load)):
                    uses += 1
        self.assertEqual(definitions, 1, "skip_if_exists 全库仅一处定义")
        self.assertEqual(uses, 2, "skip_if_exists 全库仅两处消费")

        skip_ifs = self._skip_if_nodes()
        skip_ids = {id(n) for ifn in skip_ifs for n in ast.walk(ifn)}
        # 用 Return 节点源码判定：PEP 701 下 f-string 会被拆成多个 Constant，
        # 直接数 Constant 不可靠；按 return 语句统计更稳定。
        skip_returns = []
        for node in ast.walk(self.fn):
            if not isinstance(node, ast.Return):
                continue
            segment = ast.get_source_segment(self.source, node) or ""
            if "订单已有" in segment and "跳过" in segment:
                skip_returns.append(node)
        self.assertEqual(len(skip_returns), 4,
                         "已有照片跳过提示数量异常，疑似新增第三条路径")
        for ret in skip_returns:
            self.assertIn(id(ret), skip_ids,
                          "所有‘已有照片则跳过’提示都必须位于 skip_if_exists 分支内")


@unittest.skipIf(automation is None,
                 "automation.py 依赖不可用，C 部分以静态断言替代")
class TestExecutionChainDynamic(unittest.TestCase):
    """新增链路 C 组动态验证：用 stub CDP 跑真实 _run_one_cdp（11）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = self._tmp.name
        for i in range(4):
            with open(os.path.join(self.folder, f"photo_{i}.jpg"), "wb") as f:
                f.write(b"\xff\xd8\xff\xd9")
        self.logs = []
        self.cfg = {
            "options": {"skip_if_has_photos": True, "dry_run": False},
            "cdp": {"force_topmost": False},
        }
        self.engine = automation.AutomationEngine(
            self.cfg, self.logs.append, automation.RunControl())
        self.engine.cdp = self._make_fake_cdp(existing=3)
        self.opened = []
        self.selected = []
        self.engine._open_upload_dialog_cdp = lambda: (self.opened.append(1) or 12345)
        self.engine._select_files_in_dialog = (
            lambda dlg, chunk, folder: (self.selected.append(list(chunk)) or True))

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _make_fake_cdp(existing):
        class FakeCdp:
            def page(self_inner):
                return "photo"

            def has_photo_input(self_inner):
                return True

            def goto_page(self_inner, name):
                return True

            def enter_barcode(self_inner, barcode):
                return {"ok": True}

            def wait_order_loaded(self_inner, timeout=10):
                return True

            def wait_order_info(self_inner, barcode, timeout=6):
                return None

            def stable_uploaded_photo_count(self_inner, timeout=6):
                return existing

            def wait_upload_complete(self_inner, start, count, timeout=90):
                return True, f"完成(start={start},count={count})"
        return FakeCdp()

    def _run(self, force_upload, dry=False, folder=None):
        self.cfg["options"]["dry_run"] = dry
        task = TaskRecord(index=1, barcode="A", folder=folder or self.folder,
                          folder_exists=True, file_count=4, status="待执行",
                          force_upload=force_upload)
        with mock.patch.object(automation.time, "sleep", return_value=None):
            return self.engine._run_one_cdp(task)

    def _expected_chunk_count(self):
        # 文件名框有长度上限，长临时路径会把 4 张拆成多批；按生产逻辑计算期望批数
        files = self.engine._collect_folder_files(self.folder)
        return len(self.engine._chunk_files_by_length(files))

    def test_c11a_force_upload_formal_run_does_not_skip(self):
        ok, msg = self._run(force_upload=True, dry=False)
        self.assertTrue(ok)
        self.assertNotIn("跳过：订单已有", msg)
        self.assertIn("完成（精准模式，4 张）", msg)
        expected = self._expected_chunk_count()
        self.assertEqual(len(self.opened), expected,
                         "必须按生产分批数打开文件选择对话框走完整上传")
        self.assertEqual(len(self.selected), expected)
        self.assertEqual(sum(len(chunk) for chunk in self.selected), 4)

    def test_c11b_without_flag_formal_run_still_skips(self):
        ok, msg = self._run(force_upload=False, dry=False)
        self.assertTrue(ok)
        # existing=3 < 本地4张，走“疑似未传完”分支；两种文案都属于既有照片拦截
        self.assertTrue("跳过：订单已有" in msg, msg)
        self.assertEqual(self.opened, [], "不应打开对话框")

    def test_c11c_force_upload_dry_run_does_not_warn_skip(self):
        ok, msg = self._run(force_upload=True, dry=True)
        self.assertTrue(ok)
        self.assertNotIn("跳过", msg)
        self.assertIn("将上传 4 张", msg)

    def test_c11d_without_flag_dry_run_warns_skip(self):
        ok, msg = self._run(force_upload=False, dry=True)
        self.assertTrue(ok)
        self.assertIn("跳过", msg)
        self.assertIn("人工核对", msg)

    def test_c11e_full_chain_history_mismatch_reaches_upload(self):
        # 全链路：历史 A=3 成功 → 清单 A=4 张 → 标记 force_upload → 执行层不跳过
        with tempfile.TemporaryDirectory() as hist_dir:
            write_result_csv(hist_dir, "执行结果_20260918_010000.csv",
                             [result_row(1, "A", "3", "成功")])
            history, _ = upload_history.load_uploaded_barcodes(hist_dir)
            task = make_task("A", 4)
            task.folder = self.folder
            self.assertEqual(upload_history.match_tasks([task], history), (0, 1))
            self.assertIs(task.force_upload, True)
            self.cfg["options"]["dry_run"] = False
            with mock.patch.object(automation.time, "sleep", return_value=None):
                ok, msg = self.engine._run_one_cdp(task)
            self.assertTrue(ok)
            self.assertNotIn("跳过：订单已有", msg)
            self.assertEqual(len(self.opened), self._expected_chunk_count())


if __name__ == "__main__":
    unittest.main(verbosity=2)
