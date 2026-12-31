# 演进记录与六要素证据链

## 演进六要素证据链（每次迭代必填）

1. **触发条件（Trigger）**：明确指出触发本次演进的具体失败案例、门禁缺口或新增业务需求，不凭空重构。
2. **证据等级（Evidence Grade）**：标注 `A`（原始官方/归档实据）、`B`（历史导出核对）、`C`（人工录屏/口述观察）或 `S`（合成边界用例），未证实决策保持 `待核`。
3. **适用范围（Scope）**：显式限定 `site / flow / product / stage / until`，禁止将单品、单一站点或成熟期规则静默泛化到新品期或其他站点。
4. **旧版失效证据（Prior Failure）**：保留可复现的失败输入、错误码或误算对照，证明旧版缺陷真实存在。
5. **相邻反例与证伪条件（Neighbor Counterexamples & Falsification）**：为每条新规则列出至少一个相邻反例（如常青品标题含 Christmas Gift 不得误杀、铺货-B40 不得误判为 B4、仅本次口吻不得通过长期审批），并写明失效时的证伪条件。
6. **回归验证与自动回滚方案（Regression & Rollback Plan）**：变更必须先在 `kernel/release_gate.py` 临时隔离工作区通过 AST 安全扫描、代码行数预算、全量单元测试与 Dev 门禁校验；切换后若冒烟或校验失败，必须自动字节级回滚代码并确保 `memory/events` 与 `outputs` 字节不变。

## Round 1 演进证据表（baseline → carbon-neon）

| 升级项 | 触发条件 | 证据等级 | 适用范围 | 旧版失效证据 | 相邻反例与证伪条件 | 回归与回滚验证 |
|---|---|---|---|---|---|---|
| 1. 跨表锁格与 `--sheet` 强隔离（`kernel/excel.py`） | G0.1 审计暴露无表名锁格与跨表修改绕过风险 | A/S | `listing` 全部站点与工作簿 | `--sheet Sheet --lock U3` 时传入 `{"费用!U3":"HACK"}` 未被拦截 | 同表未锁格 `Sheet!W3` 应放行；若业务确需同时改多表须拆次调用，禁止隐式跨表 | `test_cross_sheet_lock` + `G0.1` 门禁 + `release_gate.py` 自动回滚 |
| 2. 仓库脱敏与 `SEED_HASH` 更新（`seed_0001_baseline.json`、`evals/fixtures/*`） | G0.4 隐私扫描在受管夹具检出 44 处真实店铺/ASIN/MSKU 残留 | A/B | 全部受管初始档案与单测夹具 | `privacy_guard.scan_paths` 返回 `residual_sensitive_count=44` | 合成编号 `B0DEV*` 与脱敏文案不得触发误报；若新增真实 token 立即阻断 | `privacy_guard.py --verify-suites` 零残留 + `canary_recall=1.0` |
| 3. 零终端聊天审批与档案/快照增量提案（`kernel/journal.py`、`ops.py`） | G0.3 禁用 `stdin.isatty()` 终端阻塞，D3.2 要求免改 seed 新增 `product_fact`/`snapshot` | B/S | 全流程共享审批与单品档案/快照 | 旧 `promote()` 在非 TTY 聊天环境直接抛 `PermissionError`，且拒绝 `product_fact`/`snapshot` | 带否定/引号/疑问/「仅本次」回复、错误 `#验证码`、`[范围]`、过期或重放必须拒批 | `test_chat_bound_approval`、`test_product_fact_snapshot_and_ads_stage` + `G0.3`/`D3.2` |
| 4. 严格读取器、表尾跳过、店铺后缀站点推断与跨表采样（`tools/tables.py`） | G0.4/G0.5/D3.3 暴露同义列冲突、原始长浮点超 20 字符报错、缺站点列静默默认 UK 及跨表代号撞车 | B/S | 全业务 CSV/XLSX 读取与脱敏采样 | `MSKU`+`SKU` 冲突报错；`-0.053399999999999996` 报错；`Shop1-FR` 被标 UK；`sample()` 周月异键同映 `K1` | 同键跨表应保持同代号，异键必为不同代号；显式或推断站点不符保留真实站点并隔离 | `test_cross_table_sample_inequality`、`test_weekly_edges_and_site_inference` + 领星原表 `input_raw_detail.xlsx` 直读 |
| 5. 四层隔离、季节品标题护栏、周标边界与广告阶段分层（`tools/work.py`） | G0.5/D1/D2 暴露单行 `#N/A` 拖垮全表、圣诞品漏检、常青礼盒误杀、`B40` 误判 `B4`、G18 静默标 B3 及 UK `launch`/DE 高 ACOS 误放行 | B/C/S | `restock`、`weekly_label`、`selection`、`sp_ads` | 1 行 `#N/A` 致 `rc=2`；`Christmas Picks` 流出 338 件；`铺货-B40` 误留；`launch` 套用 25% 线；组出价与词出价混同 | `"Soy Candle Gift Box, Birthday & Christmas Gift for Women"` 不得误杀，`"Window Stickers for Halloween Party"` 必拦截；若口径经确认变更则用新卡替换 | `test_seasonal_and_dirty_isolation`、`test_weekly_edges_and_site_inference`、`test_compare_gbp_under_de` + `D1`/`D2` |
| 6. 多行合并表头与新品期无 ASIN 续行采集（`tools/capture.py`） | D3.1 真实 WPS 多行合并模板无法稳定定位 `U3`/`V3` 手改及空 ASIN 站点续行 | A/B | `outputs/*.xlsx` 人工手改比对 | 旧 `cells()` 仅读第 1 行导致双行合并表头冲突或主键缺失 | 未改副本与仅改格式副本必须报告 0 处值改动；单行显式主键重复仍严拒 | `test_merged_header_capture` + `01_staged_draft.xlsx -> 02_f151_human_u3v3.xlsx` 实测 |
| 7. 通用 Hamilton 精确分摊与隔离发布回滚门禁（`tools/work.py`、`ops.py`、`kernel/release_gate.py`） | G0.7/D4.1/D4.2 要求通用精确到分分摊并恢复代码演进隔离校验与字节级回滚 | S | `freight_allocation`/`--allocate` 及代码自演进发布 | 旧版无通用分摊入口且无代码发布回滚门禁 | 0/负/缺失/`#N/A` 权重单列待核，全 0 权重与混币种必拒算；修改 `memory/events`/`outputs`/`inbox`/裁判路径必拦截并在切换失败后字节还原 | `test_allocation`、`test_release_gate` + `G0.7` |

## 5798c14 → 2.0

- 冷启动实验发现未先重建数据库时，旧版会漏掉单品不兼容词和锁格事实。直接校验固定初始档案和增量事件，取消两套数据库、重复发布快照、运行时自安装代码和多份发布清单。
- 旧版手动和后台同步分叉，后台有忽略失败的路径。合并成唯一提交与检查实现。只传核验过的经验，不再自动扫代码目录。私库历史保留旧实现。
- 同一读取器负责欧陆格式、缺失、公式和表头。计算、交付、复盘分离。新增正常退出告警、原稿仍在时的另存为、重排、未授权卡、历史回看及跨机复用验收。
- 旧版发布流程把候选脚本放到临时目录执行，仍可通过绝对路径读本机。日常改规矩改为受限数据，新增程序走独立维护审查。测试案例中的三色灯和六周覆盖不代表任何真实家庭决策。

## Round 3 · 从 7a64eff 演进

| 触发 | 等级 | 范围 | 旧失败 | 反例与失效条件 | 回归与回滚 |
|---|---|---|---|---|---|
| 写表边界 | S | listing 和全部草案 | 省略 sheet 可写第二页，表头可变公式 | 显式授权第二页可写非锁格，公式仍禁改 | 回读两页与首表列位，保留原件 |
| 审批与重试 | S | 全站点单卡 | 完整编号替代验证码，重复码也可过 | 签发时有效，到期即失效，完成不可再用 | 断点续办，同范围新卡回退 |
| 读取与计算 | B/S | 选品、备货、周标、核差、分摊 | 横幅、错误主键、Sum、逗号小数误算 | 非新品不能按新品保留，双零有有效月值可回退，部分库存不强求等式 | Dev 回放与合成异常表，未确认项留待核 |
| 词与活动 | S | 分店铺、站点、商品、阶段 | 跨品混用参数、尾号重复 | 新品无成熟参数，未知阶段只供试算，边界词不可误杀 | 分组与连续号回归，草案由人核对 |
| 复盘与同步 | S | 两机事件 | 正常待核遗漏月表异键，远端代码可混入 | 同键保持相同，异键不同，结构证据不得进入 context | 无原件合成复现，入站异常在变基前停止 |
| 发布与技能 | S | 维护者副本 | 暂存缺件、生产增量混入、备份随进程消失 | 新增直属模块允许，嵌套路径、链接、缺 Dev 文件阻断 | 全量自检、故障注入、持久 rollback 与 recover，技能只读时用镜像 |
