# s9 监督与运维接入说明 (`cz.becoming.fund`)

供 Grok Bot **`s9`** 持续监督、巡检与管理 **破产重整特殊机会专户平台 (`cz.becoming.fund`)** 的标准接口与运维手册。

## 1. 一键巡检接口（建议 s9 定时轮询）

- **统一监督总览 JSON**：`https://cz.becoming.fund/data/s9_status.json`
  - 包含：`generated_at`（最新刷新时间）、`health`（管线与智谱 GLM 运行状态/报错）、`portfolio_10m`（1000万模型净值、持仓与盈亏）、`signals_summary`（今日核心建仓/试探/兑现/硬否决计数）、`top_build_core`、`hard_veto_alerts`、`backtest_snapshot`。
- **细分数据接口**：
  - 实盘跟踪与交易指令：`https://cz.becoming.fund/data/sma_live_tracker.json`
  - 组合回测与 5 年避坑图谱：`https://cz.becoming.fund/data/sma_backtest.json`
  - 智谱 GLM 投委会每日研判：`https://cz.becoming.fund/data/zhipu_ai_brief.json`
  - 管线健康与各步骤耗时：`https://cz.becoming.fund/data/pipeline_health.json`

## 2. 告警判定规则（供 s9 自动触发提醒）

1. **数据过期告警**：`s9_status.json` 中 `generated_at` 距当前超过 **18 小时**（正常每日 `07:55 / 12:45 / 20:55` 刷新）。
2. **硬否决持仓告警**：`portfolio_10m.holdings` 中任意持仓出现在 `hard_veto_alerts` 或触发面值预警（`< ¥1.15`）。
3. **AI 引擎降级告警**：`health.ai_status != "active"`（例如智谱余额不足 `1113` 或套餐到期 `1309`）。
4. **组合回撤保护告警**：模型净值较历史高点回撤超过 `15%`。

## 3. 服务器路径与常用运维命令（阿里云 `47.94.233.5`）

- 后端工作目录：`/opt/restructuring-pipeline/work/`
- 环境变量（含 Tushare / 智谱密钥）：`/opt/restructuring-pipeline/pipeline.env`
- 前端发布软链：`/var/www/restructuring-research/current`
- 定时任务配置：`/etc/cron.d/restructuring-pipeline`
- 手动触发完整刷新：`/opt/restructuring-pipeline/run.sh manual`
- 单独刷新智谱研判与 `s9_status.json`：
  ```bash
  set -a; . /opt/restructuring-pipeline/pipeline.env; set +a
  /opt/restructuring-pipeline/venv/bin/python /opt/restructuring-pipeline/work/zhipu_sma_analyst.py
  ```
- GitHub 源码仓库：`https://github.com/caijing666666/cz-restructuring-sma`
