# 破产重整特殊机会专户投研与交易平台 (`cz.becoming.fund`)

面向 **1000 万 – 5000 万 RMB 公募基金专户（SMA）** 的中国 A 股破产重整事件驱动量化投研、回测、风险排雷与实盘跟踪平台。

## 核心架构

- **`backend/`**：Python 自动化数据管线、1000 万+ 专户组合回测引擎与实盘跟踪系统
  - `sma_portfolio_backtest.py`：2018–2026 全样本（344 家真实 A 股重整公司，含 82 家已退市标的，**零幸存者偏差**）组合回测引擎，严格 T+1 开盘撮合、一字涨跌停/停牌顺延、15% 当日成交额流动性上限、动态冲击成本与 1000 万/3000 万/5000 万/1 亿元容量压力测试。
  - `sma_live_tracker.py`：实时五道专户门槛审查（法律排雷、事件窗口、1.25–3.80 元估值安全带、ADV20 ≥ 1500 万流动性、防追高）、今日可执行交易指令（`BUILD_CORE` / `PROBE_HALF` / `HARVEST_EXIT` / `HARD_VETO`）、未来催化日历及 1000 万模拟实盘账本。
  - `restructuring_intelligence.py` / `restructuring_domain.py` / `restructuring_terms.py`：巨潮资讯公告抓取、PDF 正文解析、12 阶段生命周期识别与核心条款提取。
  - `daily_agent_pipeline.py`：每日 07:55 / 12:45 / 20:55 自动定时调度管线。
- **`frontend/`**：零外部 CDN 依赖（严格兼容 Nginx CSP）的机构级投研与交易前端，含交互式 SVG 净值/回撤曲线、分年度表现表、容量压力测试、12 阶段事件研究、模拟实盘账本、交易指令队列与标的深度尽调弹窗。

## 部署方式

1. 后端管线部署于阿里云服务器 `/opt/restructuring-pipeline/work/`，环境变量配置于 `/opt/restructuring-pipeline/pipeline.env`（不入库）。
2. 前端静态站点采用原子软链切换发布至 `/var/www/restructuring-research/releases/<timestamp>` 并指向 `/var/www/restructuring-research/current`（共享 `/var/www/restructuring-research/data`）。
