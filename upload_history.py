# -*- coding: utf-8 -*-
"""
upload_history.py — 历史上传记录比对模块
==========================================
职责：
  扫描 输出结果/执行结果_*.csv 历史文件，提取每个条码「最近一次成功上传」的照片数量，
  供导入清单时按「条码 + 照片数量」联合判定：
    · 数量一致   → 标记「已上传」，无需再次过系统对比；
    · 数量不一致 → 保持「待执行」，本次进行完整上传（二次上传）。

设计要点：
  · 可作为历史依据的状态列 = 成功 / 已上传（失败/跳过不算）；
    「已上传」是历史比对后写入结果的派生状态，本质就是“历史上成功上传过且数量一致”，
    再次导入时必须继续作为历史依据。结果 CSV 是按次导出的，新一轮导出会把「已上传」
    行一并写入；若旧日志被清理/滚动，只认「成功」就会让这些条目失去历史依据而被重传。
  · 同一份结果 CSV 内若同时出现「成功」与「已上传」，以实际执行的「成功」为准，
    「已上传」不得覆盖它（派生状态不能伪造出从未上传过的数量）；跨文件仍按时间顺序后写覆盖先写；
  · 「已上传」行的文件数列为 "-" 时（导出时文件夹缺失）不携带可用数量，直接忽略，
    避免用展示占位符覆盖此前明确成功记录的数量、把已上传条目打回重传；
  · CSV 前 4 行是 # 开头的注释行，真正表头为：序号/条码/文件夹位置/文件数/结果/耗时(秒)/备注；
  · 条码按文本处理并 strip，避免前导零丢失；空行跳过；
  · 任意一个文件解析失败不影响其余文件（容错）；
  · 结果文件名形如 执行结果_YYYYMMDD_HHMMSS.csv，字典序即时间顺序，
    同一条码按“后写覆盖先写”保留最近一次成功记录。

取数策略：取「最近一次成功记录」的数量，而不是“任一历史数量一致即跳过”。
理由：最近一次成功上传最能反映订单当前在云端的照片状态，只有当它与本次清单
的文件数一致时才可安全跳过。若采用“任一历史一致即跳过”，当订单先传 N 张、
后补传到 M 张、随后清单又改回 N 张时，云端仍是 M 张却会被误判为已上传，
导致照片无法同步。历史数量缺失（无法解析）时按“不一致”处理，宁可重传也不误跳过。

关于 TaskRecord.file_count 与 display_files：
  file_count 是文件夹内实际文件数（int），display_files 是写 CSV 时的展示文本
  （文件夹不存在时为 "-"）。历史比对使用 int 数值，与导入时的 file_count 直接比较。
"""
import csv
import glob
import os
from typing import Dict, List, Optional, Tuple

from csv_import import TaskRecord

# 结果 CSV 中可作为「历史上已成功上传」依据的状态
STATUS_SUCCESS = "成功"        # 执行层实际成功（含“订单已有照片则跳过”的成功返回）
STATUS_UPLOADED = "已上传"     # 历史比对后跳过的派生成功状态，需跨次延续为历史依据


def _parse_count(cell: str) -> Optional[int]:
    """把结果 CSV 的「文件数」单元格解析为非负整数；无法解析时返回 None。

    None 表示该条历史成功记录没有可用的数量信息，比对时按“数量不一致”处理，
    这样宁可重新完整上传，也不会因为缺少数量而误跳过。

    Args:
        cell: CSV 的「文件数」列原始文本。

    Returns:
        解析出的非负整数，或 None。
    """
    text = (cell or "").strip()
    if not text:
        return None
    try:
        value = int(float(text))  # 兼容 "3" 与 "3.0" 两种写法
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def load_uploaded_barcodes(result_dir: str) -> Tuple[Dict[str, Optional[int]], int]:
    """扫描结果目录下所有 执行结果_*.csv，返回每个条码最近一次成功上传的照片数量。

    Args:
        result_dir: 执行结果所在目录。

    Returns:
        (history, files) 二元组：
          · history: dict[条码 -> 最近一次成功记录的照片数量]，数量为 None 表示
                     该次记录缺少可用数量（比对时按不一致处理）；
          · files: 实际成功读取的 CSV 份数（用于界面日志提示）。

    容错：单个 CSV 解析失败会跳过，不影响其余文件。
    """
    history: Dict[str, Optional[int]] = {}
    files = 0
    if not result_dir or not os.path.isdir(result_dir):
        return history, files

    # 文件名按 YYYYMMDD_HHMMSS 排序即为时间顺序；后写覆盖先写，
    # 最终留下的是该条码最近一次成功记录（成功或已上传）的数量。
    for path in sorted(glob.glob(os.path.join(result_dir, "执行结果_*.csv"))):
        try:
            with open(path, encoding="utf-8-sig", newline="") as f:
                rows = list(csv.reader(f))
        except Exception:
            continue
        files += 1

        # 先汇总本文件内的候选：同文件里「成功」优先于「已上传」。
        # 一条导出记录里同一条码可能同时出现两种状态（如清单中有重复行），
        # 只有实际执行的「成功」能证明本次上传数量，派生状态不得覆盖它。
        file_records: Dict[str, Tuple[Optional[int], bool]] = {}
        for row in rows:
            if not row or len(row) < 5:
                continue
            if (row[0] or "").strip().startswith("#"):
                continue
            barcode = (row[1] or "").strip()
            status = (row[4] or "").strip()
            if not barcode:
                continue

            if status == STATUS_SUCCESS:
                # 明确成功：数量无法解析时仍写入 None，比对按“不一致”处理（宁可重传不误跳过）
                file_records[barcode] = (_parse_count(row[3]), True)
            elif status == STATUS_UPLOADED:
                count = _parse_count(row[3])
                if count is None:
                    # 「已上传」行常因导出时文件夹缺失而写成 "-"，它没有新的数量证据，
                    # 忽略它以免覆盖旧日志里明确成功记录的数量、造成已上传条目重复上传
                    continue
                previous = file_records.get(barcode)
                if previous is None or not previous[1]:
                    file_records[barcode] = (count, False)

        # 本文件候选按时间顺序写回总历史，后写文件覆盖先写文件
        for barcode, (count, _is_explicit) in file_records.items():
            history[barcode] = count
    return history, files


def match_tasks(tasks: List[TaskRecord],
                history: Dict[str, Optional[int]]) -> Tuple[int, int]:
    """按「条码 + 照片数量」联合判定，把数量一致的历史成功任务标记为 已上传。

    判定规则：
      · 只处理 status == "待执行" 的任务，不覆盖已有执行状态
        （成功/失败/跳过/进行中/已上传保持原样）；
      · 条码命中历史且数量一致 → status="已上传"，本次跳过，并清除可能残留的强制上传标记；
      · 条码命中历史但数量不一致（或历史数量缺失）→ 保持"待执行"并写入提示，
        本次进行完整上传（二次上传）。

    Args:
        tasks: 本次导入的任务列表（TaskRecord）。
        history: load_uploaded_barcodes 返回的 条码->最近成功数量 映射。

    Returns:
        (uploaded, mismatch) 二元组：
          · uploaded —— 数量一致、被标记为「已上传」的任务数；
          · mismatch —— 数量不一致、需重新上传的任务数。
    """
    uploaded = 0
    mismatch = 0
    for t in tasks:
        if t.status != "待执行":
            continue
        barcode = (t.barcode or "").strip()
        if barcode not in history:
            continue

        hist_count = history[barcode]
        cur_count = t.file_count
        # 只有历史数量可用、本次数量有效且两者相等时才跳过
        if hist_count is not None and cur_count >= 0 and hist_count == cur_count:
            t.status = "已上传"
            # 数量一致即无需强制上传；防止同一任务对象重跑时残留上一次的 force_upload
            t.force_upload = False
            t.note = f"历史已上传（{hist_count} 张，与本次数量一致，本次不再执行）"
            uploaded += 1
        else:
            hist_text = str(hist_count) if hist_count is not None else "未知"
            tip = (f"历史上传 {hist_text} 张 / 本次 {cur_count} 张，数量不一致，"
                   f"需重新完整上传（二次上传）")
            t.note = f"{t.note}；{tip}" if t.note else tip
            # 打上强制上传标记：执行层据此绕过“订单已有照片则跳过”的拦截
            t.force_upload = True
            mismatch += 1
    return uploaded, mismatch
