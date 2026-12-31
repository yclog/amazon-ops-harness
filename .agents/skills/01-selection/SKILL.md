---
name: 01-selection
description: 选品和报价初筛。
---

# 选品和报价初筛

先读 KERNEL.md、ROUTER.md 与 AGENTS.md。唯一入口为 `python ops.py`。先查 `python ops.py context selection --site <站点>`，商品与阶段仅填已知范围。只交只读草案，人工决定后台操作。

按站点、批次与子体核 ASIN。估算和实际报价分列，按可售包装核人民币成本。严格低于 60 元才过初筛，缺报价、零价或错误值待询价。父体不得与子体相加。G06–G10 未定先保留缺口。

`python ops.py selection inbox/报价.csv --site UK --output outputs/选品草案.xlsx`
