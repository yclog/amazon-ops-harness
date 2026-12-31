---
name: 04-sp-ads
description: 搜索词与只读活动草案。
---

# 搜索词与只读活动草案

先读 KERNEL.md、ROUTER.md 与 AGENTS.md。唯一入口为 `python ops.py`。先查 `python ops.py context sp_ads --site <站点>`，商品与阶段仅填已知范围。只交只读草案，人工决定后台操作。

按店铺、站点、商品与阶段核对广告归因列。多商品逐组查档案，单品参数不外推。排除不兼容和已投词，缺订单、零点击、零单、高 ACOS 待核。仅 UK 成熟期使用确认的三档线与预算出价。未传阶段的 UK 兼容试算标为 unconfirmed_assumed_mature，禁止直接投放。新品期及欧元站不得套成熟期参数，高 ACOS 隔离为 unconfirmed_acos_limit(G21)。

`python ops.py sp_ads inbox/词.csv --site UK --product-id <商品> --stage mature --margin 12 --existing inbox/活动.csv --output outputs/广告草案.xlsx`。已有词也可逐行放 UTF-8 文本。仅家人操作后台。回执及报告用 `python ops.py decision <动作编号> --receipt <本机回执> --report <报告>`，混杂因素另列，原件仅本机留存。
