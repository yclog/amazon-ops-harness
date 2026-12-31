# 欧洲站运营工作台

Windows 和 macOS 使用 Python 3.10+、openpyxl 3.1+ 和 Git。原始文件放 inbox，家人告诉助手要做什么即可。管理员首次在运行脚本的同一 Python 安装 openpyxl。新副本直接读共享记录，无需初始化数据库。参见 [业务速查](ROUTER.md) 和 [安全约定](KERNEL.md)。

## 日常

```sh
python ops.py context listing --site UK --product-id uk_px7909_cable
python ops.py listing inbox/文案.xlsx --site UK --product-id uk_px7909_cable --lock U3,V3 --updates inbox/改动.json --output outputs/新文案.xlsx
python ops.py weekly_label inbox/week.xlsx --site DE --month inbox/month.xlsx --output outputs/周标.xlsx
python ops.py restock inbox/库存.csv --site UK --output outputs/备货.xlsx
python ops.py sp_ads inbox/广告.csv --site UK --product-id uk_B0DEV00024 --stage mature --margin 12
python ops.py freight_allocation inbox/运费分摊.csv --allocate SKU 计费重 --total 1000 --currency CNY --output outputs/分摊.xlsx
python ops.py review
```

改动文件如 `{"W3":"仅适用于已确认接口"}`。长描用 `listing --site UK --description "多行正文" --search-terms "..."`，当前校验 How to Use 和 Important Notes 两个非空章节、HTML 2000 字符及 249 字节搜索词。工作簿仅支持普通 xlsx 局部修改，锁格默认跨工作表生效，默认只写首表，指定 `--sheet` 时只写目标表。宏、复杂图形、签名、外部连接和 Excel 缓存不保证保真，保留原件并在 WPS 复核。只读计算支持 UTF-8 CSV 和 xlsx/xlsm。

## 无额度留痕

- 业务入口自动记任务、异常、成功但需复核的行和初稿。切片用字段别名、同键代号（周表与月表共享映射表，保持相等与不等关系）、至多六行及异常占位符。问题过多只抽样，解析前失败可能仅有结构线索。完整资料不出本机。
- `review` 和同步会只读比对 outputs 下的已交付文件。另存为留在该目录或子目录。支持普通单行表头和双行合并表头（含无 ASIN 的新品期站点续行），按表名和稳定主键识别，歧义待核。快照或差异不当作本人确认。
- 聊天须先经本人授权接入一次。可将客户端的本项目用户输入事件以标准输入交给 `python ops.py capture`，格式为含 cwd、prompt 的对象。也可把环境变量 OPS_SESSIONS 指向获准的会话目录，按 session_meta 和 response_item 增量采集，默认仅读 memory/runtime/sessions 下主动提供的 jsonl。两种来源选一种。未接入时明确报告，无法感知未提供给本机的聊天。关键词只辅助归类。不得用真实对话做共享样例。
- `memory/views/REVIEW_INBOX.md` 看本机覆盖、异常样本、手改、反馈、跨机观察计数及已确认经验。广告动作仅在家人核对后用 `decision 动作编号 --receipt 本机回执 --confounder 同期改价 --report 后续报告` 关联。文件摘要不是后台真实性证明。
- Windows 双击 sync.cmd，Mac 执行 ./sync.sh。可选 tools/install_autosync_win.cmd 设置 Windows 定时任务。先在可联网设备上绑定 origin 同名分支。自动同步仅提交本机签收的新经验；代码、手动暂存、未识别文件、冲突、断网和重建失败都会中止。请阅读终端或 memory/runtime/sync.log。确认没有进程后才可清理意外断电留下的锁。维护者单独审查代码更新。

## 把一次纠偏变成下一次的做法

1. 先核对差异、条件、反例和失效时间。只把短的脱敏业务结论写成卡。运行 `python ops.py init '<卡片对象>'` 在 `evolution/candidates` 拟卡，并返回本机审批卡（含 `#验证码`、`[范围]` 与 `reply_template`）：

```json
{"kind":"recipe","flow":"freight","site":"DE","value":["单号","应付","实付"]}
```

2. 家人直接在聊天中核对并回复审批卡要求的精确确认语、验证码与范围，例如 `确认共享 #a1b2c3d4 [site=DE|flow=freight|product=|stage=]`（长期规则或替换用 `以后长期替换`）。随后运行：

```sh
python ops.py promote <候选编号> --approval "确认共享 #a1b2c3d4 [site=DE|flow=freight|product=|stage=]"
```

审批卡 24 小时有效、单次使用且绑定内容摘要，拒绝引用/否定/疑问/仅本次等模糊回复。不可代人确认。单卡一事，不复制原话。
3. 新对账先用 `python ops.py freight inbox/bill.csv --site DE --compare 单号 应付 实付` 试算，差额为实付减应付；同站点复用后省掉 `--compare`。按权重/货值分摊可用 `python ops.py freight_allocation inbox/weights.csv --allocate SKU 计费重 --total 1000 --currency CNY`（也支持 JSON 规格输入），按 Hamilton 最大余数法守恒到分，异常权重单列待核。
4. 卡片支持 `fact`、`lock`、`positive`、`negative`、`reject`、`temporary`（必填 `until`）、`product_fact`、`snapshot` 加 `product`，`lesson` 为通用经验，`guide` 为站点人工流程。`policy` 支持 `restock` 的周数和 `weekly_label` 的 `classic` / `traffic`。替换须带旧卡 id 作为 `replaces`，回退用同范围新卡恢复旧值。`context` 可用 `--as-of` 日期或带时区的时间回看。未采纳提案仅留本地。保护措施不能被卡片取消。

## 维护

- 唯一发布信任边界是维护者审过的代码、私库已提交的历史及本机本人确认。自动流程不运行候选代码、不改 `.agents`。代码更新通过 `kernel/release_gate.py` 在临时隔离副本中完成 AST、行数预算、单测与 Dev 门禁校验后再切换，任何切换后异常自动字节级回滚且保持 `memory/events` 与 `outputs` 字节不变。
- 新算法或业务工具单独在隔离副本开发，先加失败用例，再回放安全、业务、历史样本和路由。通过后以独立提交发布。回滚代码保留 `memory/events` 和 `runtime`，复核新旧口径兼容。
- 自动同步只适合经验分支的日常增量；信任私库的维护者。远端含任何未审查代码变更时中止，同步前须由维护者单独处理。Git 线性历史、同盘硬链接和本地文件锁是运行条件。
- 运行 `uv run --no-project --offline --with openpyxl python -m unittest discover -s evals -v`。用临时目录生成两台机器、模拟时钟和表，网络传输故障注入，绝不调用真实推送。测试不读本机私人会话。

## 本轮使用说明

- `python ops.py review --days 14` 可调整复盘天数。报告列出结构证据编号，用 `python ops.py reproduce <证据编号>` 在另一台已同步的机器上查看代号、键关系及合成试算。仅分享固定字段、类别和键代号。金额、数量、词、路径、原件与手改明细均留在本机。结构试算无法还原数值、文本或所有解析错误，不能当作已确认规则。
- 审批卡列明原值、新值与保留边界。以本机实际模板为准，签发时起算，到期瞬间失效。中断后用同一条本人回复重试同一编号，完成后不能重放。
- 读取器在前 12 行查找可信表头。主表可用 `--header-row 4`，多表有歧义时用 `--sheet 周 --month 月表.xlsx --month-sheet 月`。广告活动 CSV/XLSX 传 `--existing`，已有词逐行文本也可用该参数。UK 省略阶段保留成熟期试算字段，仅供核对。多商品不共用命令行单品毛利和阶段。详见业务速查。
- 只读 Skills 环境优先查看 [本轮镜像](evolution/skills_sync/)。镜像位于本机，自动同步不发布代码或技能。

### 维护者命令

`python ops.py validate` 自检当前副本。对已人工审查的源码目录，先用 `python ops.py validate <目录>`，再用 `python ops.py release <目录>`。仅允许根目录指定文件和 kernel、tools 的直属 Python 模块。暂存只复制固定初始档案、测试材料、程序和必要文档。自检依赖 Dev 清单内全部文件，新克隆可能因忽略规则缺少 CSV/XLSX。显示 BLOCKED 时先由维护者补齐可信副本。隔离副本不能替代系统级沙箱，禁止拿未经审查的脚本试跑。

发布记录与备份保存在 `memory/runtime/releases/<发布编号>/`。用 `python ops.py rollback <发布编号>` 恢复代码。意外中断后用 `python ops.py recover` 恢复未完成切换。若发布后文件又被修改，先人工核对，避免覆盖后续工作。自动同步在变基前逐个核对入站提交与文件，拒绝非事件路径。
