---
name: 05-restock
description: 备货与库存异常。
---

# 备货与库存异常

先读 KERNEL.md、ROUTER.md 与 AGENTS.md。唯一入口为 `python ops.py`。先查 `python ops.py context restock --site <站点>`，商品与阶段仅填已知范围。只交只读草案，人工决定后台操作。

按店铺、站点、ASIN 合周销，同组库存须一致。可用已含待调仓。完整分项核等式，部分分项仅查是否超出可用。缺值、错误、冲突不补零。G24 核库存范围，G25 核季节与截止日。单品季节标记、标题季节性、暴涨均需复核，零缺口仍提示。区分理论缺口、常规量、待核量与未知项。

`python ops.py restock inbox/库存.csv --site UK --output outputs/备货草案.xlsx`
