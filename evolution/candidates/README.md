# 候选自演进工作区（Evolution Candidates）

所有对可变外壳（`ROUTER.md`、`skills-src/`、`tools/`、`contracts/`、`views/`、`evals/workflows/`）的修改，必须先通过：

```bash
python kernel/release_gate.py init-candidate --id <run_id>
```

在 `evolution/candidates/<run_id>/` 内独立施工，避免直接污染根目录稳定生产文件，并规避 Codex 默认 `.agents/` 目录只读沙箱限制。
验收通过后由 `python kernel/release_gate.py promote --candidate <run_id>` 原子安装并刷新 `kernel/release_manifest.json`。
