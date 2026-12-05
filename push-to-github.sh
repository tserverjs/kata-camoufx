#!/usr/bin/env bash
# 一键创建 kata-camoufx 仓库并推送代码
# 用法：
#   1) 设置一个有 repo 权限的 token：export GITHUB_TOKEN=ghp_xxx...
#      （生成入口：https://github.com/settings/tokens  → 勾选 repo 权限）
#   2) 可选：改成公开仓库：export REPO_PRIVATE=false
#   3) bash push-to-github.sh
set -euo pipefail

OWNER="${GH_OWNER:-tserverjs}"
REPO="kata-camoufx"
: "${GITHUB_TOKEN:?请先 export GITHUB_TOKEN=你的token（需要 repo 权限）}"

# 默认私有，可用 REPO_PRIVATE=false 改为公开
REPO_PRIVATE="${REPO_PRIVATE:-true}"

cd "$(dirname "$0")"

# 1. 创建仓库（已存在则跳过）
if gh api "repos/${OWNER}/${REPO}" >/dev/null 2>&1; then
  echo "仓库 ${OWNER}/${REPO} 已存在，跳过创建"
else
  echo "正在创建仓库 ${OWNER}/${REPO} (private=${REPO_PRIVATE})..."
  gh repo create "${OWNER}/${REPO}" \
    --private="${REPO_PRIVATE}" \
    --description "Katabump 自动续期监控（Camoufox 免费版，开源免 key，GitHub Actions 每日定时）" \
    2>/dev/null || {
      # gh 不可用时退回 REST API
      echo "gh 创建失败，改用 REST API..."
      curl -sS -f -X POST \
        -H "Authorization: Bearer ${GITHUB_TOKEN}" \
        -H "Accept: application/vnd.github+json" \
        "https://api.github.com/user/repos" \
        -d "{\"name\":\"${REPO}\",\"private\":${REPO_PRIVATE},\"description\":\"Katabump auto-renew monitor (Camoufox free, open source, no key)\"}" \
        | grep -E '"full_name"' || true
    }
fi

# 2. 推送
echo "推送代码到 ${OWNER}/${REPO} ..."
git init -q
git checkout -q -b main 2>/dev/null || git checkout -q main
git add .github README.md renew-auto.py renew-auto.py.back
git -c user.name="tserverjs" -c user.email="tserverjs@users.noreply.github.com" \
  commit -q -m "switch to Camoufox (free, open source, no license key)"
git push -q -f "https://${GITHUB_TOKEN}@github.com/${OWNER}/${REPO}.git" main

echo "✅ 完成：https://github.com/${OWNER}/${REPO}"
echo "下一步：进仓库 Settings → Secrets and variables → Actions，添加 KATABUMP_USER / KATABUMP_PASS / WECHAT_WEBHOOK_KEY（可选 GOST_PROXY）。"
