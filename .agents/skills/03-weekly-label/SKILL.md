---
name: 03-weekly-label
description: 周标与月表核对。
---

# 周标与月表核对

先读 KERNEL.md、ROUTER.md 与 AGENTS.md。唯一入口为 `python ops.py`。先查 `python ops.py context weekly_label --site <站点>`，商品与阶段仅填已知范围。只交只读草案，人工决定后台操作。

按店铺、站点、ASIN 匹配，重复主键停算，月表独有行列入 ignored_items。G16 空白或错误原标待核，G17 完整特殊标签保留，非新品、B40 不匹配。经典口径双零用非零月毛利，缺失或月毛利也为零按 G18 待核。三色灯只按已确认站点执行。覆盖变化不能推断销量增长。

`python ops.py weekly_label inbox/周.xlsx --site DE --sheet 周 --month inbox/月.xlsx --month-sheet 月 --output outputs/周标草案.xlsx`
