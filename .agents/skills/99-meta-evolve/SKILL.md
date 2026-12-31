---
name: 99-meta-evolve
description: 脱敏经验与维护发布。
---

# 脱敏经验与维护发布

先读 KERNEL.md、ROUTER.md 与 AGENTS.md。唯一入口为 `python ops.py`。先查 `python ops.py context <业务名> --site <站点>`，商品与阶段仅填已知范围。只交只读草案，人工决定后台操作。

先查本地样表和有效经验。熟活默认零打扰。遇到新流程、改规矩、共创样板、冲突、大幅手改或 G01–G25 待核时，按目标与单位、缺失与异常、店铺与站点、失效条件与反例逐轮追问。最多提 3 个改变决策的问题，每题附「➡️ 推荐答案」和理由。随时可选「先按推荐出待核草案，未决项标待核」。

先说废什么、立什么、保什么，给「以后长期替换 / 仅本次 / 先不改」。用 `python ops.py init '<脱敏卡片对象>'` 拟卡。本人在聊天中回复精确确认语、唯一 #验证码、[具名范围] 后，才用 `python ops.py promote <候选编号> --approval "<聊天原文>"`。引用、否定、疑问、临时回复均不作长期授权。不得代答。

新对账用 --compare 单号 应付 实付。分摊用 freight_allocation 或 --allocate 主键列 权重列 --total 总额。只交待核草案。

`python ops.py review --days 14` 看覆盖与待核，`python ops.py reproduce <证据编号>` 核合成结构。原表、回执、切片、聊天和手改只留本机，观察不能确认规则。自动同步只收核验事件，禁止候选脚本。维护者记录触发、证据等级、范围、旧失败、反例、回归与回滚。仅对已人工审查的源文件运行 `python ops.py validate <目录>` 和 `python ops.py release <目录>`。用 `python ops.py rollback <发布编号>` 回退或 `python ops.py recover` 恢复中断。
