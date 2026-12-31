---
name: xlsx-safe
description: 原表只读与新文件校验。
---

# 原表只读与新文件校验

先读 KERNEL.md、ROUTER.md 与 AGENTS.md。唯一入口为 `python ops.py`。先查 `python ops.py context listing --site <站点>`，商品与阶段仅填已知范围。只交只读草案，人工决定后台操作。

仅局部修改普通 xlsx。默认只写首表，指定 --sheet 只写该表。无表名锁格跨表保护，公式不可改。原件只读，输出必须是 outputs 中的新文件。保存后核对表名、顺序、合并区域、值和公式，图形、签名、外链和缓存另行复核。读取自动识别前 12 行，可用 --header-row 指定行号。未缓存公式不得当零。

`python ops.py listing inbox/表.xlsx --site DE --sheet 文案 --lock U3,V3 --updates inbox/改动.json --output outputs/新草案.xlsx`。用 `python ops.py review --days 14` 查看手改。
