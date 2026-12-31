# 欧洲站运营工作台

Windows 和 macOS 使用 Python 3.10+、openpyxl 3.1+ 和 Git。原始文件放 inbox，家人告诉助手要做什么即可。管理员首次在运行脚本的同一 Python 安装 openpyxl。新副本直接读共享记录，无需初始化数据库。参见 [业务速查](ROUTER.md) 和 [安全约定](KERNEL.md)。

## 日常

```sh
python ops.py context listing --site UK --product-id uk_dc7909_cable
python ops.py listing inbox/文案.xlsx --site UK --product-id uk_dc7909_cable --lock U3,V3 --updates inbox/改动.json --output outputs/新文案.xlsx
python ops.py weekly_label inbox/week.xlsx --site DE --month inbox/month.xlsx --output outputs/周标.xlsx
python ops.py restock inbox/库存.csv --site UK --output outputs/备货.xlsx
python ops.py sp_ads inbox/广告.csv --site UK --product-id uk_B0H6J67Z82 --margin 12
python ops.py review
```

改动文件如 `{"W3":"仅适用于已确认接口"}`。长描用 `listing --site UK --description "多行正文" --search-terms "..." `，当前校验 How to Use 和 Important Notes 两个非空章节、HTML 2000 字符及 249 字节搜索词。工作簿仅支持普通 xlsx 局部修改。宏、复杂图形、签名、外部连接和 Excel 缓存不保证保真，保留原件并在 WPS 复核。只读计算支持 UTF-8 CSV 和 xlsx/xlsm。

## 无额度留痕

- 业务入口自动记任务、异常、成功但需复核的行和初稿。切片用字段别名、同键代号、至多六行及异常占位符。问题过多只抽样，解析前失败可能仅有结构线索。完整资料不出本机。
- `review` 和同步会只读比对 outputs 下的已交付文件。另存为留在该目录或子目录。按表名和稳定主键识别，歧义待核。无主键仅同路径位置比较。快照或差异不当作本人确认。
- 聊天须先经本人授权接入一次。可将客户端的本项目用户输入事件以标准输入交给 `python ops.py capture`，格式为含 cwd、prompt 的对象。也可把环境变量 OPS_SESSIONS 指向获准的会话目录，按 session_meta 和 response_item 增量采集，默认仅读 memory/runtime/sessions 下主动提供的 jsonl。两种来源选一种。未接入时明确报告，无法感知未提供给本机的聊天。关键词只辅助归类。不得用真实对话做共享样例。
- `memory/views/REVIEW_INBOX.md` 看本机覆盖、异常样本、手改、反馈、跨机观察计数及已确认经验。广告动作仅在家人核对后用 `decision 动作编号 --receipt 本机回执 --confounder 同期改价 --report 后续报告` 关联。文件摘要不是后台真实性证明。
- Windows 双击 sync.cmd，Mac 执行 ./sync.sh。可选 tools/install_autosync_win.cmd 设置 Windows 定时任务。先在可联网设备上绑定 origin 同名分支。自动同步仅提交本机签收的新经验；代码、手动暂存、未识别文件、冲突、断网和重建失败都会中止。请阅读终端或 memory/runtime/sync.log。确认没有进程后才可清理意外断电留下的锁。维护者单独审查代码更新。

## 把一次纠偏变成下一次的做法

1. 先核对差异、条件、反例和失效时间。只把短的脱敏业务结论写成卡。运行 `python ops.py init '<卡片对象>'` 只在 evolution/candidates 下拟卡。例子由维护者按实际业务替换：

```json
{"kind":"recipe","flow":"freight","site":"DE","value":["单号","应付","实付"]}
```

2. 本人亲自运行 `python ops.py promote 候选编号` 核对并确认。长期变更仅接受独立输入「以后长期替换」，普通卡为「确认共享」。不可代输。单卡一事，不复制原话。只有手工审核能区分任意短文本与私人信息。
3. 新对账先用 `python ops.py freight inbox/bill.csv --site DE --compare 单号 应付 实付` 试算，差额为实付减应付。同站点复用后省掉 --compare。该能力限单表逐行核差，不能替代分摊和汇率换算。
4. 卡片支持 fact、lock、positive、negative、reject、temporary（必填 until）加 product，lesson 为通用经验，guide 为站点人工流程。policy 支持 restock 的周数和 weekly_label 的 classic / traffic。替换须带旧卡 id 作为 replaces，回退用同范围新卡恢复旧值。context 可用 --as-of 日期或带时区的时间回看。未采纳提案仅留本地。保护措施不能被卡片取消。

## 维护

- 唯一发布信任边界是维护者审过的代码、私库已提交的历史及本机本人确认。自动流程不运行候选代码、不改 .agents。拒绝多文件候选、路径跳转和链接。拥有相同系统账号的恶意程序仍能伪造输入或改写文件。运行不可信代码需独立无网络环境、无凭据、无生产目录挂载；普通临时目录不提供此隔离。
- 新算法或业务工具单独在隔离副本开发，先加失败用例，再回放安全、业务、历史样本和路由。通过后以独立提交发布。回滚代码保留 memory/events 和 runtime，复核新旧口径兼容。旧版的运行库与快照仍在原机，未自动导入。除固定初始档案外的旧格式事件需先人工脱敏迁移，遇到不识别记录会停止，切勿直接删除。
- 自动同步只适合经验分支的日常增量；信任私库的维护者。远端已合入的代码将随分支拉取。Git 线性历史、同盘硬链接和本地文件锁是运行条件。大规模历史的查询和比对成本随文件数增加。
- 运行 `uv run --no-project --offline --with openpyxl python -m unittest discover -s evals -v`。用临时目录生成两台机器、模拟时钟和表，网络传输故障注入，绝不调用真实推送。测试不读本机私人会话。
