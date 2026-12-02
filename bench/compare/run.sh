#!/usr/bin/env bash
# Compare four Odoo MCP servers on throwaway Odoo 17, 18 and 19 databases.
#
#   bench/compare/run.sh [17 18 19]
#
# Needs Docker and uv. Builds one image per server (bench/compare/Dockerfile),
# then for each Odoo version: starts the example stack, seeds it with
# examples/smoke_odoo.py, runs run_compare.py and removes the stack and its
# volumes. Results: bench/compare/results/odoo-<major>.json.
set -euo pipefail
cd "$(dirname "$0")/../.."
export DEMO_DB_PASSWORD="${DEMO_DB_PASSWORD:-throwaway-db-password}"
compose() { docker compose -p odoo-mcp-smoke -f examples/docker-compose.yml "$@"; }
trap 'compose down -v >/dev/null 2>&1 || true' EXIT
versions=("$@")
[[ ${#versions[@]} -gt 0 ]] || versions=(17 18 19)

uv build -q -o bench/compare/dist
for target in readonly ivnvxd erpipe pantalytics; do
  docker build -q --target "$target" -t "mcpcmp-$target" bench/compare >/dev/null
done

for major in "${versions[@]}"; do
  echo "== Odoo $major"
  compose down -v >/dev/null 2>&1 || true
  ODOO_IMAGE="odoo:$major.0" compose up -d >/dev/null
  for _ in $(seq 90); do
    curl -fsS -o /dev/null -m 3 http://127.0.0.1:8069/web/database/selector && break
    sleep 2
  done
  curl -fsS -o /dev/null -m 3 http://127.0.0.1:8069/web/database/selector || { echo "Odoo $major did not start" >&2; exit 1; }
  uv run --frozen python examples/smoke_odoo.py seed | tail -n 1
  uv run --frozen --with tiktoken==0.12.0 python bench/compare/run_compare.py
  compose down -v >/dev/null
done
