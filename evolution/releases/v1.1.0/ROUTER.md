# ROUTER.md — 业务流程路由表（可自主演化）

本表定义当前生产可用的业务流程。**所有预设流程均可经家人明确授权后重写、合并或退役。**

```json
{
  "registry_version": 1,
  "workflows": [
    {
      "workflow_id": "selection",
      "skill_path": ".agents/skills/01-selection/SKILL.md",
      "lifecycle_state": "active",
      "risk_level": "medium",
      "independent_evidence_count": 2,
      "accepts": ["选品", "选品初筛", "利润测算", "1688报价评估", "竞品候选"],
      "excludes": ["在售广告调整", "备货缺口测算"]
    },
    {
      "workflow_id": "listing",
      "skill_path": ".agents/skills/02-listing/SKILL.md",
      "lifecycle_state": "active",
      "risk_level": "medium",
      "independent_evidence_count": 2,
      "accepts": ["写Listing", "优化五点", "长描述转HTML", "后台搜索词校验", "多站点文案"],
      "excludes": ["SP搜索词扩词建组", "周打标"]
    },
    {
      "workflow_id": "weekly_label",
      "skill_path": ".agents/skills/03-weekly-label/SKILL.md",
      "lifecycle_state": "active",
      "risk_level": "medium",
      "independent_evidence_count": 2,
      "accepts": ["周打标", "B1-B4分级", "ASIN打标签", "标签复核"],
      "excludes": ["新建广告活动", "选品初筛"]
    },
    {
      "workflow_id": "sp_ads",
      "skill_path": ".agents/skills/04-sp-ads/SKILL.md",
      "lifecycle_state": "active",
      "risk_level": "high",
      "independent_evidence_count": 2,
      "accepts": ["SP广告复查", "搜索词筛选", "建广告结构", "ACOS安全线排查"],
      "excludes": ["Listing文案撰写", "海运运费分摊"]
    },
    {
      "workflow_id": "restock",
      "skill_path": ".agents/skills/05-restock/SKILL.md",
      "lifecycle_state": "active",
      "risk_level": "high",
      "independent_evidence_count": 2,
      "accepts": ["备货测算", "库存缺口", "补货预警", "待调仓核对"],
      "excludes": ["单纯物流轨迹查询", "Listing文案优化"]
    }
  ]
}
```

## 未命中任何预设流程时（零预设新业务孵化入口）
立即加载 `.agents/skills/99-meta-evolve/SKILL.md` 与 `.agents/skills/98-business-grill/SKILL.md`，按 **`Explore -> Candidate -> Trial -> Active`** 四阶段从零孵化新流程（先陪家人问透核心口径并完成本次交付，再按意愿沉淀为独立 Skill、脚本、数据契约和考题）。
