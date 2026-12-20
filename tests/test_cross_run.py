# -*- coding: utf-8 -*-
"""
tests/test_cross_run.py
=======================
「跨次重复上传」Bug 的独立回归验证（v1.13 的 40 个用例只覆盖单次导入判定，
未覆盖「上传完成 → 导出结果 CSV → 再次导入」的跨次闭环，故补充本文件）。

用户报告的问题：被判定「已上传」（紫色跳过）的条目，在后续导入/执行中仍被重复上传。
根因：结果 CSV 会把「已上传」行一并写出，但旧 load_uploaded_barcodes 只认「成功」，
      这些条目再次导入时失去历史依据 → 回退为「待执行」→ 重复上传。

本测试分三组：
  A. 跨次闭环（重点）：用真实 csv_import.import_list + 生产同款导出格式，
     模拟「成功 → 导出 → 再导入 → 导出已上传 → 再导入」多轮闭环，证明不再重复上传；
  B. 防误跳过：数量不一致仍重传、成功优先、后写覆盖、'-' 占位符忽略等原需求不被破坏；
  C. 状态语义与兼容：force_upload 清零、非待执行状态不被改写、前导零/容错、
     run_batch 只取「待执行」的静态+求值验证。

约束：只用标准库；所有 CSV / 文件夹写在 tempfile 临时目录，不碰真实「输出结果/」，
不改生产代码 / config.json；每个用例自建自清，可重复运行。

运行：
    py -3 -m unittest discover -s tests -p "test_*.py" -v
"""
import ast
import csv
import os
import sys
import tempfile
import unittest

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

import csv_import  # noqa: E402
import upload_history  # noqa: E402
from csv_import import TaskRecord  # noqa: E402

# 与 main.py::_export_results 写出的「执行结果_*.csv」完全一致的注释行与表头
RESULT_HEADER_LINES = [
    "# 洗衣管家 - 照片批量上传助手 v1.0 执行结果",
    "# 导出时间：2026-09-18 17:31:19",
    "# 合计：3 条，成功 1，失败 1，跳过 1",
]
RESULT_HEADER = ["序号", "条码", "文件夹位置", "文件数", "结果", "耗时(秒)", "备注"]


# --------------------------------------------------------------------------- #
# 通用辅助
# --------------------------------------------------------------------------- #
def write_result_csv(directory, filename, rows):
    """按生产格式写一份执行结果 CSV（含 3 行注释 + 表头，utf-8-sig）。"""
    path = os.path.join(directory, filename)
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        for line in RESULT_HEADER_LINES:
            f.write(line + "\n")
        writer = csv.writer(f)
        writer.writerow(RESULT_HEADER)
        for row in rows:
            writer.writerow(row)
    return path


def result_row(index, barcode, display_count, status, folder="E:\\p",
               duration="1.0", note=""):
    """构造一行执行结果；display_count 对应 TaskRecord.display_files 文本。"""
    return [index, barcode, folder, display_count, status, duration, note]


def make_task(barcode, file_count, status="待执行", note="",
              folder_exists=True, force_upload=False):
    """构造一条本次导入的任务；force_upload 可预设以验证清零。"""
    return TaskRecord(index=1, barcode=barcode, folder="E:\\p",
                      folder_exists=folder_exists, file_count=file_count,
                      status=status, note=note, force_upload=force_upload)


class CrossRunHarness:
    """闭环仿真台：真实导入 + 历史比对 + 生产同款导出。"""

    def __init__(self, root):
        self.root = root
        self.result_dir = os.path.join(root, "输出结果")
        self.folders_root = os.path.join(root, "清单文件夹")
        os.makedirs(self.result_dir, exist_ok=True)
        os.makedirs(self.folders_root, exist_ok=True)
        self._manifest_no = 0

    def create_folder(self, barcode, count):
        """造一个含 count 个真实文件的文件夹，供 import_list 统计文件数。"""
        folder = os.path.join(self.folders_root, barcode)
        os.makedirs(folder, exist_ok=True)
        for i in range(count):
            with open(os.path.join(folder, "photo_%02d.jpg" % i), "wb") as f:
                f.write(b"\xff\xd8\xff\xd9")
        return folder

    def import_manifest(self, spec):
        """用生产 import_list 导入清单。spec: [(条码, 文件数), ...]。"""
        self._manifest_no += 1
        path = os.path.join(self.root, "清单_%02d.csv" % self._manifest_no)
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["条码", "文件位置"])
            for barcode, _count in spec:
                writer.writerow([barcode, self.create_folder(barcode, _count)])
        tasks, _report = csv_import.import_list(path, check_folder=True)
        return tasks

    def apply_history(self, tasks):
        """复刻 main.py::_on_import 中历史比对流程（load + match）。"""
        history, nfiles = upload_history.load_uploaded_barcodes(self.result_dir)
        if history:
            upload_history.match_tasks(tasks, history)
        return history, nfiles

    def export(self, tasks, stamp):
        """复刻 main.py::_export_results 的 CSV 部分（done 集合 + display_files）。"""
        done = [t for t in tasks
                if t.status in ("成功", "失败", "跳过", "已上传")]
        rows = []
        for t in done:
            rows.append([t.index, t.barcode, t.folder, t.display_files,
                         t.status, f"{t.duration:.1f}" if t.duration else "-",
                         t.note])
        write_result_csv(self.result_dir, "执行结果_%s.csv" % stamp, rows)
        return rows

    @staticmethod
    def uploadable(tasks):
        """复刻 automation.py::run_batch 的 todo = [t if status=='待执行']。"""
        return [t for t in tasks if t.status == "待执行"]


# --------------------------------------------------------------------------- #
# A 组：跨次闭环（本次重点，旧 40 用例缺失）
# --------------------------------------------------------------------------- #
class TestCrossRunClosedLoop(unittest.TestCase):
    """证明「成功/已上传 → 导出 → 再导入」闭环不再重复上传。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.h = CrossRunHarness(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_a1_success_export_then_reimport_marks_uploaded_no_reupload(self):
        # Arrange：第 1 次导入 3 张，执行成功并导出（CSV 含「成功」行，数量 3）
        tasks = self.h.import_manifest([("A001", 3)])
        self.assertEqual([t.status for t in tasks], ["待执行"])
        self.assertEqual(tasks[0].file_count, 3, "真实文件夹应有 3 个文件")
        tasks[0].status = "成功"          # 模拟 run_batch 执行成功
        tasks[0].duration = 1.2
        exported = self.h.export(tasks, "20260918_010000")
        self.assertEqual(exported[0][3], "3")
        self.assertEqual(exported[0][4], "成功")

        # Act：再次导入同一清单（3 张）→ 历史比对
        tasks2 = self.h.import_manifest([("A001", 3)])
        history, nfiles = self.h.apply_history(tasks2)

        # Assert：命中历史 3，标记已上传跳过，run_batch 无待执行项（不重复上传）
        self.assertEqual(nfiles, 1)
        self.assertEqual(history.get("A001"), 3)
        self.assertEqual(tasks2[0].status, "已上传")
        self.assertIs(tasks2[0].force_upload, False)
        self.assertIn("历史已上传", tasks2[0].note)
        self.assertEqual(self.h.uploadable(tasks2), [],
                         "跨次导入后不应再有任何待执行条目（否则会重复上传）")

    def test_a2_uploaded_status_row_alone_is_history_basis(self):
        # Arrange：结果 CSV 里只有「已上传」行（数量 3）——修复前完全读不到
        write_result_csv(self.h.result_dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "B002", "3", "已上传")])

        # Act
        history, files = upload_history.load_uploaded_barcodes(self.h.result_dir)
        task = make_task("B002", 3)
        upload_history.match_tasks([task], history)

        # Assert：可延续为历史依据，条目标记已上传
        self.assertEqual(files, 1)
        self.assertEqual(history.get("B002"), 3,
                         "「已上传」行必须作为历史依据（修复前会丢失该条码）")
        self.assertEqual(task.status, "已上传")
        self.assertEqual(self.h.uploadable([task]), [])

    def test_a3_old_success_csv_cleaned_only_uploaded_csv_survives(self):
        # Arrange：旧「成功」CSV 存在，新「已上传」CSV 存在，然后清理掉旧文件
        old = write_result_csv(self.h.result_dir, "执行结果_20260917_010000.csv",
                               [result_row(1, "C003", "3", "成功")])
        write_result_csv(self.h.result_dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "C003", "3", "已上传")])
        os.remove(old)  # 模拟旧日志被清理/滚动

        # Act
        history, files = upload_history.load_uploaded_barcodes(self.h.result_dir)
        task = make_task("C003", 3)
        upload_history.match_tasks([task], history)

        # Assert：仅凭「已上传」CSV 仍能识别，不回退待执行
        self.assertEqual(files, 1)
        self.assertEqual(history.get("C003"), 3)
        self.assertEqual(task.status, "已上传")
        self.assertIs(task.force_upload, False)

    def test_a4_three_consecutive_rounds_idempotent_no_reupload(self):
        # 第 1 轮：成功(3) → 导出
        t1 = self.h.import_manifest([("D004", 3)])
        t1[0].status = "成功"
        t1[0].duration = 1.0
        self.h.export(t1, "20260918_010000")

        # 第 2/3/4 轮：每次导入→已上传→再把「已上传」导出，验证幂等
        for rnd, stamp in ((2, "20260918_020000"),
                           (3, "20260918_030000"),
                           (4, "20260918_040000")):
            with self.subTest(round=rnd):
                tasks = self.h.import_manifest([("D004", 3)])
                history, _ = self.h.apply_history(tasks)
                self.assertEqual(history.get("D004"), 3)
                self.assertEqual(tasks[0].status, "已上传")
                self.assertIs(tasks[0].force_upload, False)
                self.assertEqual(self.h.uploadable(tasks), [],
                                 "每一轮都不得产生待执行（重复上传）条目")
                if rnd < 4:
                    exported = self.h.export(tasks, stamp)
                    self.assertEqual(exported[0][4], "已上传")
                    self.assertEqual(exported[0][3], "3")

        history, files = upload_history.load_uploaded_barcodes(self.h.result_dir)
        self.assertEqual(files, 3, "共 3 份结果 CSV（成功 1 + 已上传 2）")
        self.assertEqual(history.get("D004"), 3)

    def test_a4b_only_uploaded_logs_survive_across_rounds_idempotent(self):
        # 更严苛闭环：第 1 轮成功 → 第 2 轮凭成功 CSV 标记「已上传」并导出；
        # 随后清理唯一的成功 CSV，第 3/4 轮仅靠「已上传」CSV 延续历史。
        # 修复前的旧逻辑读不到「已上传」，第 3 轮起必然回退为待执行 → 重复上传。
        t1 = self.h.import_manifest([("D004B", 3)])
        t1[0].status = "成功"
        t1[0].duration = 1.0
        self.h.export(t1, "20260918_010000")

        # 第 2 轮：此时成功 CSV 仍在，正常命中并标记「已上传」，再导出
        t2 = self.h.import_manifest([("D004B", 3)])
        history, _ = self.h.apply_history(t2)
        self.assertEqual(history.get("D004B"), 3)
        self.assertEqual(t2[0].status, "已上传")
        self.h.export(t2, "20260918_020000")

        # 清理唯一成功 CSV：此后仅靠两份「已上传」CSV 延续
        os.remove(os.path.join(self.h.result_dir, "执行结果_20260918_010000.csv"))

        for rnd, stamp in ((3, "20260918_030000"),
                           (4, "20260918_040000")):
            with self.subTest(round=rnd):
                tasks = self.h.import_manifest([("D004B", 3)])
                history, _ = self.h.apply_history(tasks)
                self.assertEqual(history.get("D004B"), 3,
                                 "仅剩「已上传」CSV 时也必须命中历史（修复前会丢）")
                self.assertEqual(tasks[0].status, "已上传")
                self.assertEqual(self.h.uploadable(tasks), [],
                                 "每一轮都不得产生待执行（重复上传）条目")
                self.h.export(tasks, stamp)  # 把「已上传」结果再次导出，供下一轮读取

        history, files = upload_history.load_uploaded_barcodes(self.h.result_dir)
        self.assertEqual(files, 3, "仅剩 3 份「已上传」CSV")
        self.assertEqual(history.get("D004B"), 3)


# --------------------------------------------------------------------------- #
# B 组：防误跳过（确保修复未破坏「数量不一致需重传」原需求）
# --------------------------------------------------------------------------- #
class TestCrossRunSafety(unittest.TestCase):
    """验证修复没有放宽「数量一致才跳过」的安全边界。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_b5_uploaded_count_mismatch_stays_pending_with_force_upload(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "E005", "3", "已上传")])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("E005"), 3)

        task = make_task("E005", 4)
        self.assertEqual(upload_history.match_tasks([task], history), (0, 1))
        self.assertEqual(task.status, "待执行")
        self.assertIs(task.force_upload, True)
        self.assertIn("二次上传", task.note)

    def test_b6_success_wins_over_uploaded_in_same_file(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv", [
            result_row(1, "F006", "3", "成功"),
            result_row(2, "F006", "5", "已上传"),
        ])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("F006"), 3, "同文件内派生状态不得覆盖明确成功")

        skip = make_task("F006", 3)
        self.assertEqual(upload_history.match_tasks([skip], history), (1, 0))
        self.assertEqual(skip.status, "已上传")
        reup = make_task("F006", 5)
        self.assertEqual(upload_history.match_tasks([reup], history), (0, 1))
        self.assertEqual(reup.status, "待执行")
        self.assertIs(reup.force_upload, True)

    def test_b6b_success_wins_regardless_of_row_order(self):
        # 调换顺序：已上传在前、成功在后，仍须以成功的 3 为准
        write_result_csv(self.dir, "执行结果_20260918_010000.csv", [
            result_row(1, "F006", "5", "已上传"),
            result_row(2, "F006", "3", "成功"),
        ])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("F006"), 3)

    def test_b7_later_file_overwrites_earlier_file(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "G007", "3", "已上传")])
        write_result_csv(self.dir, "执行结果_20260918_020000.csv",
                         [result_row(1, "G007", "5", "成功")])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("G007"), 5, "跨文件后写覆盖先写")

        t5 = make_task("G007", 5)
        self.assertEqual(upload_history.match_tasks([t5], history), (1, 0))
        self.assertEqual(t5.status, "已上传")
        t3 = make_task("G007", 3)
        self.assertEqual(upload_history.match_tasks([t3], history), (0, 1))
        self.assertEqual(t3.status, "待执行")

    def test_b8_uploaded_dash_ignored_preserves_prior_success(self):
        # 同一文件：成功(3) 之后出现「已上传」占位符 '-'，不得覆盖 3
        write_result_csv(self.dir, "执行结果_20260918_010000.csv", [
            result_row(1, "H008", "3", "成功"),
            result_row(2, "H008", "-", "已上传"),
        ])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("H008"), 3)
        task = make_task("H008", 3)
        self.assertEqual(upload_history.match_tasks([task], history), (1, 0))
        self.assertEqual(task.status, "已上传",
                         "'-' 占位符不得把已上传条目打回重传")

    def test_b8b_uploaded_dash_in_later_file_keeps_earlier_success(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "H008", "3", "成功")])
        write_result_csv(self.dir, "执行结果_20260918_020000.csv",
                         [result_row(1, "H008", "-", "已上传")])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("H008"), 3)
        task = make_task("H008", 3)
        self.assertEqual(upload_history.match_tasks([task], history), (1, 0))

    def test_b8c_uploaded_dash_alone_yields_no_history(self):
        # 无可解析数量且无先前成功记录 → 完全忽略（保守，不凭空造历史）
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "H008", "-", "已上传")])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertNotIn("H008", history)

    def test_b9_explicit_success_dash_becomes_none_forces_reupload(self):
        write_result_csv(self.dir, "执行结果_20260918_010000.csv",
                         [result_row(1, "I009", "-", "成功")])
        history, _ = upload_history.load_uploaded_barcodes(self.dir)
        self.assertIn("I009", history)
        self.assertIsNone(history["I009"])
        task = make_task("I009", 3)
        self.assertEqual(upload_history.match_tasks([task], history), (0, 1))
        self.assertEqual(task.status, "待执行")
        self.assertIs(task.force_upload, True)
        self.assertIn("未知", task.note)


# --------------------------------------------------------------------------- #
# C 组：状态语义与兼容
# --------------------------------------------------------------------------- #
class TestCrossRunSemantics(unittest.TestCase):
    """force_upload 清零、非待执行保护、前导零/浮点/坏文件容错。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = self._tmp.name

    def tearDown(self):
        self._tmp.cleanup()

    def test_c10_equal_count_clears_preset_force_upload(self):
        # Arrange：重跑残留的 force_upload=True，历史数量一致
        task = make_task("J010", 3, force_upload=True)
        # Act
        uploaded, mismatch = upload_history.match_tasks([task], {"J010": 3})
        # Assert
        self.assertEqual((uploaded, mismatch), (1, 0))
        self.assertEqual(task.status, "已上传")
        self.assertIs(task.force_upload, False, "数量一致必须清零重跑残留标记")

    def test_c11_non_pending_statuses_not_rewritten(self):
        for status in ("成功", "失败", "跳过", "进行中", "已上传"):
            for preset in (False, True):
                with self.subTest(status=status, preset=preset):
                    task = make_task("K011", 4, status=status,
                                     force_upload=preset)
                    note_before = task.note
                    self.assertEqual(
                        upload_history.match_tasks([task], {"K011": 3}),
                        (0, 0))
                    self.assertEqual(task.status, status)
                    self.assertIs(task.force_upload, preset)
                    self.assertEqual(task.note, note_before)

    def test_c12_leading_zero_float_count_and_bad_csv_tolerance(self):
        # 前导零条码 + "3.0" 可解析（来自「已上传」行）
        write_result_csv(self.dir, "执行结果_20260918_010000.csv", [
            result_row(1, "00123", "3.0", "已上传"),
            ["4", "SHORT_ROW", "E:\\p"],  # 列数不足 → 整行跳过
        ])
        # 编码损坏文件：不得影响好文件
        with open(os.path.join(self.dir, "执行结果_20260918_000000.csv"),
                  "wb") as f:
            f.write(b"\xff\xfe\x00\x80\x81\xffinvalid")

        history, files = upload_history.load_uploaded_barcodes(self.dir)
        self.assertEqual(history.get("00123"), 3, "前导零保留，'3.0' 可解析")
        self.assertNotIn(123, history)
        self.assertNotIn("SHORT_ROW", history)
        self.assertEqual(files, 1, "坏文件被跳过，好文件仍被读取")


class TestRunBatchOnlyPending(unittest.TestCase):
    """C13：静态 + 求值验证 run_batch 只取「待执行」，已上传不会被上传。"""

    def test_c13_run_batch_todo_filter_excludes_uploaded(self):
        path = os.path.join(_PROJECT_ROOT, "automation.py")
        with open(path, encoding="utf-8") as f:
            source = f.read()
        tree = ast.parse(source, filename="automation.py")
        fn = next(n for n in ast.walk(tree)
                  if isinstance(n, ast.FunctionDef) and n.name == "run_batch")

        # 取 run_batch 中「todo = [t for t in tasks if ...]」的列表推导式
        comp_assigns = [n for n in ast.walk(fn)
                        if isinstance(n, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id == "todo"
                                for t in n.targets)
                        and isinstance(n.value, ast.ListComp)]
        self.assertEqual(len(comp_assigns), 1, "run_batch 的 todo 推导式应唯一")
        expr = ast.Expression(body=comp_assigns[0].value)
        ast.fix_missing_locations(expr)
        code = compile(expr, "automation.py:run_batch.todo", "eval")

        # 用真实的过滤表达式对混合任务列表求值
        pending = make_task("P", 3, status="待执行")
        uploaded = make_task("U", 3, status="已上传")
        success = make_task("S", 3, status="成功")
        skipped = make_task("K", 3, status="跳过")
        all_tasks = [uploaded, pending, success, skipped]
        result = eval(code, {"tasks": all_tasks})

        self.assertEqual(result, [pending],
                         "run_batch 只能挑选「待执行」，已上传条目绝不会再次上传")
        segment = ast.get_source_segment(source, comp_assigns[0]) or ""
        self.assertIn('"待执行"', segment)


if __name__ == "__main__":
    unittest.main(verbosity=2)
