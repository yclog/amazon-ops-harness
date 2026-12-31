---
name: 02-listing
description: 商品文案与锁格回填。
---

# 商品文案与锁格回填

先读 KERNEL.md、ROUTER.md 与 AGENTS.md。唯一入口为 `python ops.py`。先查 `python ops.py context listing --site <站点>`，商品与阶段仅填已知范围。只交只读草案，人工决定后台操作。

只写已证实的规格、兼容性与限制。竞品仅作参考，错用场景缺退货证据按 G15 记录预期落差。先用 `python ops.py listing --site UK --description "<多行正文>" --search-terms "<词>"` 检查正文、How to Use、Important Notes、HTML 2000 字符和词的 UTF-8 249 字节上限。

`python ops.py listing inbox/文案.xlsx --site UK --product-id <商品> --sheet 文案 --lock U3,V3 --updates inbox/改动.json --output outputs/文案草案.xlsx`。禁止越表或修改公式。核对复杂对象及重算缓存。
