#!/bin/sh
# Build independent public images. Never replace a tag behind a saved run.
set -eu
cd "$(dirname "$0")"
test "$(id -u)" != 0 || { echo '请使用普通用户构建并运行黑盒。' >&2; exit 1; }
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 9) else "需要 Python 3.9+")'
node -e 'if (+process.versions.node.split(".")[0] < 20) throw Error("需要 Node.js 20+")'
docker info >/dev/null
if [ "$(uname -s)" = Darwin ]; then
  xcrun --find swiftc >/dev/null
fi
build_image() {
  tag="$1"
  shift
  if docker image inspect "$tag" >/dev/null 2>&1; then
    echo "复用已存在的镜像 $tag"
  else
    docker build --tag "$tag" "$@" .
  fi
}
build_image isolated-harness-blackbox:gateway-v1 --file Dockerfile.gateway
build_image "$(python3 -c 'import blackbox; print(blackbox.CAPABLE_IMAGE)')" \
  --file Dockerfile.agent --build-arg "BLACKBOX_UID=$(id -u)" \
  --build-arg "CODEX_VERSION=$(python3 -c 'import blackbox; print(blackbox.CLI_VERSION)')"
echo "镜像已就绪。运行 python3 verify.py 检查隔离和文件回写。"
