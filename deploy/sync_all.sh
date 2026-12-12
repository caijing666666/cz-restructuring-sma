#!/usr/bin/env bash
set -euo pipefail
REPO_DIR="/Users/laocai/Downloads/重整策略"
SERVER="root@47.94.233.5"

echo "=== 1. Uploading backend & frontend to $SERVER ==="
scp -o StrictHostKeyChecking=no "$REPO_DIR/backend/zhipu_sma_analyst.py" "$SERVER:/opt/restructuring-pipeline/work/zhipu_sma_analyst.py"
scp -o StrictHostKeyChecking=no "$REPO_DIR/frontend/index.html" "$SERVER:/var/www/restructuring-research/current/index.html"
scp -o StrictHostKeyChecking=no "$REPO_DIR/frontend/assets/app.js" "$SERVER:/var/www/restructuring-research/current/assets/app.js"

echo "=== 2. Running zhipu_sma_analyst.py (generates zhipu_ai_brief.json & s9_status.json) ==="
ssh -o StrictHostKeyChecking=no "$SERVER" "set -a; . /opt/restructuring-pipeline/pipeline.env; set +a; /opt/restructuring-pipeline/venv/bin/python /opt/restructuring-pipeline/work/zhipu_sma_analyst.py"

echo "=== 3. Committing & pushing to GitHub ==="
cd "$REPO_DIR"
git add backend/zhipu_sma_analyst.py frontend/index.html frontend/assets/app.js S9_SUPERVISION.md deploy/sync_all.sh
git commit -m "feat: add NAV audit curve, SMA compliance monitor, white-box spec, and s9 status endpoint" || true
git push origin main
echo "=== DONE ==="
