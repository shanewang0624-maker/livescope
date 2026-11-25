#!/usr/bin/env bash
# 授权完成后一次性执行：建库 -> 写 README/LICENSE -> 发 Release -> 核验 manifest
# 用法：bash tools/gh_publish.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
UP="$ROOT/dist_release/for-upload"
TAG="v0.1.2"
TITLE="观播台 · LiveScope v0.1.2"

echo "== 1. 当前账号 =="
OWNER="$(gh api user --jq .login)"
echo "owner = $OWNER"
REPO="$OWNER/livescope-releases"
echo "repo  = $REPO"

echo "== 2. 创建公开仓库（已存在则跳过）=="
if gh repo view "$REPO" >/dev/null 2>&1; then
  echo "仓库已存在，跳过创建"
else
  gh repo create "$REPO" --public \
    --description "观播台 · LiveScope 发布仓库 —— 仅供个人学习与内部测试，严禁商业用途" || true
fi

echo "== 3. 上传 README.md 与 LICENSE 到仓库根 =="
# 用 Contents API 走 gh api，避免本地 git 凭据与分支冲突
put_file() {
  local path="$1" name="$2"
  local sha
  sha="$(gh api "repos/$REPO/contents/$name" --jq .sha 2>/dev/null || true)"
  if [ -n "$sha" ]; then
    gh api -X PUT "repos/$REPO/contents/$name" \
      -f message="docs: 更新 $name" \
      -f content="$(base64 -w0 < "$path")" \
      -f sha="$sha" --jq '.commit.sha' >/dev/null
  else
    gh api -X PUT "repos/$REPO/contents/$name" \
      -f message="docs: 添加 $name（非商业声明与授权说明）" \
      -f content="$(base64 -w0 < "$path")" \
      --jq '.commit.sha' >/dev/null
  fi
  echo "  $name ok"
}
put_file "$ROOT/tools/release_repo/README.md" README.md
put_file "$ROOT/tools/release_repo/LICENSE" LICENSE

echo "== 4. 发布 Release $TAG 并上传三个附件 =="
if gh release view "$TAG" --repo "$REPO" >/dev/null 2>&1; then
  echo "Release 已存在，改为追加/覆盖附件"
  gh release upload "$TAG" --repo "$REPO" --clobber \
    "$UP/LiveScope-Setup-$TAG.zip" \
    "$UP/livescope-app-$TAG.zip" \
    "$UP/manifest.json"
else
  gh release create "$TAG" --repo "$REPO" \
    --title "$TITLE" \
    --notes-file "$ROOT/tools/release_repo/RELEASE_NOTES.md" \
    --latest \
    "$UP/LiveScope-Setup-$TAG.zip" \
    "$UP/livescope-app-$TAG.zip" \
    "$UP/manifest.json"
fi

echo "== 5. 核验线上 manifest =="
URL="https://github.com/$REPO/releases/latest/download/manifest.json"
echo "GET $URL"
curl -fsSL "$URL" -o /tmp/manifest_online.json
cat /tmp/manifest_online.json
echo
LOCAL_SHA="$(python -c "import json;print(json.load(open(r'$UP/manifest.json'))['sha256'])")"
ONLINE_SHA="$(python -c "import json;print(json.load(open('/tmp/manifest_online.json'))['sha256'])")"
echo "local  sha256 = $LOCAL_SHA"
echo "online sha256 = $ONLINE_SHA"
[ "$LOCAL_SHA" = "$ONLINE_SHA" ] && echo "SHA256 一致 ✔" || { echo "SHA256 不一致 ✘"; exit 1; }

echo
echo "== 完成 =="
echo "仓库：https://github.com/$REPO"
echo "Release：https://github.com/$REPO/releases/tag/$TAG"
echo "如账号名不是 SHANE，请同步修改 backend/updater.py 的 DEFAULT_RELEASE_REPO -> $REPO"
