---
name: xlsx-safe
description: 安全读写 Excel 工作簿规范，强制使用 kernel.artifact_guard 与 tools/excel_guard.py 保护人工格、公式与全表一致性。
---

# 安全表格操作规范（xlsx-safe）

1. **原始导出表只读**：绝不原地覆盖输入文件，一律另存新路径。
2. **先快照再局部写入**：
   - `python tools/excel_guard.py snapshot --input <原表> --output-dir outputs/snapshots`
   - `python tools/excel_guard.py patch --input <原表> --output <新表> --lock U3,V3 --updates <JSON>`
   - 内部由 `kernel/artifact_guard.py` 规范化坐标（拦截 `$U$3` / `U03` 等变形写法），并在保存后全表重读核验：任何锁格、允许清单外单元格或公式（即使换成另一条公式）发生变动，立刻删除损坏副本并报错退出。
3. **差异复核**：`python tools/excel_guard.py diff --old <原表> --new <新表>`（支持全工作表与合并单元格检查）。
4. **未缓存公式警惕**：读取数字供决策计算时，必须区分“空白/无缓存公式”与真实数字 `0`。
