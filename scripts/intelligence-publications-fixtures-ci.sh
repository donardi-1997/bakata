#!/usr/bin/env bash
# Test-only publications mounted into the already disposable admin Compose project.
set -euo pipefail
[[ "${GITHUB_ACTIONS:-}" == true && "${BAKATA_CI_FIXTURES:-}" == 1 ]]
[[ "${COMPOSE_PROJECT_NAME:-}" =~ ^bci-[0-9]+-(serial_)?browser_admin$ ]]
grep -Eq '^WP_URL=http://localhost:8080/?$' .env
export PYTHONPATH=services/intelligence
root=$(mktemp -d /tmp/bakata-ux-publications.XXXXXXXX)
mkdir "$root/marketing" "$root/portfolio" "$root/bba"
python3 scripts/fixture-marketing-center.py > "$root/marketing/marketing.json"
python3 scripts/fixture-marketing-portfolio.py > "$root/portfolio/portfolio.json"
# Rebase ONLY synthetic fixture display dates and recompute the portfolio envelope hash.
python3 - "$root" <<'PY'
from datetime import datetime, timezone
from pathlib import Path
import hashlib, json, sys
root = Path(sys.argv[1])
today = datetime.now(timezone.utc).date().isoformat()
for name in ("marketing/marketing.json", "portfolio/portfolio.json"):
    path = root / name
    data = json.loads(path.read_text())
    assert data["mode"] == "offline-review" and data["spend_authorized"] is False and data["execution_authorized"] is False
    # Fixed fixtures mature on 2026-12-22, after the current CI date.
    # Shift the synthetic display window as a unit, preserving date order.
    # This is not a new ledger export or a production publication.
    from datetime import date, timedelta
    delta = date.fromisoformat(today) - date.fromisoformat(data["as_of"])
    for row in ([data] if name.startswith("marketing/") else data["experiments"]):
        for key in ("start_utc", "end_utc", "mature_on"):
            value = row[key]
            row[key] = (date.fromisoformat(value[:10]) + delta).isoformat() + value[10:]
    data["as_of"] = today
    def canonical(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    if "portfolio_sha256" in data:
        del data["portfolio_sha256"]
        data["portfolio_sha256"] = hashlib.sha256(canonical(data).encode("ascii")).hexdigest()
    path.write_text(canonical(data))
PY
cp docs/evidence/bba-live-acceptance-report-2026-12-05.json "$root/bba/report.json"
chmod 0755 "$root" "$root/marketing" "$root/portfolio" "$root/bba"
sudo chgrp 33 "$root/marketing/marketing.json" "$root/portfolio/portfolio.json" "$root/bba/report.json"
chmod 0640 "$root/marketing/marketing.json" "$root/portfolio/portfolio.json" "$root/bba/report.json"
cat > "$root/compose.yml" <<YAML
services:
  wordpress:
    environment:
      BAKATA_MARKETING_AUTO: "1"
      BAKATA_MARKETING_PORTFOLIO_AUTO: "1"
    volumes:
      - "$root/marketing:/run/bakata-marketing-view:ro"
      - "$root/portfolio:/run/bakata-marketing-portfolio:ro"
      - "$PWD/wp-content/plugins/bakata-agent-dashboard:/var/www/html/wp-content/plugins/bakata-agent-dashboard:ro"
  cli:
    volumes:
      - "$PWD/wp-content/plugins/bakata-agent-dashboard:/var/www/html/wp-content/plugins/bakata-agent-dashboard:ro"
      - "$root/bba:/run/bakata-ux-bba:ro"
YAML
compose=(docker compose -f compose.yaml -f "$root/compose.yml")
"${compose[@]}" config --quiet
"${compose[@]}" up -d --no-deps --wait --wait-timeout 90 wordpress
"${compose[@]}" run --rm -T cli wp plugin activate bakata-agent-dashboard
"${compose[@]}" run --rm -T -e BAKATA_CI_FIXTURES=1 cli wp eval 'if (!defined("WP_CLI") || !WP_CLI || getenv("BAKATA_CI_FIXTURES") !== "1" || !in_array(wp_parse_url(home_url(),PHP_URL_HOST),["localhost","127.0.0.1"],true)) throw new RuntimeException("CI only"); $class=\Bakata\AgentDashboard\Dashboard::class; $report=$class::validateReport(file_get_contents("/run/bakata-ux-bba/report.json")); if (!$report || !$class::storeReport($report)) throw new RuntimeException("Fixture report invalid");'
# Fail immediately with a sanitized status if the real reader rejects either fixture.
"${compose[@]}" exec -T --user 33:33 wordpress php -r '
$dir="/var/www/html/wp-content/plugins/bakata-core/src/Intelligence/";
foreach(["MarketingCenterSnapshot","MarketingPortfolioSnapshot","MarketingPublishedView","MarketingPortfolioView"] as $file) require $dir.$file.".php";
foreach([\Bakata\Core\Intelligence\MarketingPublishedView::class,\Bakata\Core\Intelligence\MarketingPortfolioView::class] as $reader) {
    $status=$reader::read()["status"];
    echo $reader.": ".$status.PHP_EOL;
    if (!$reader::enabled() || $status!=="fresh") exit(1);
}'
echo "Isolated read-only marketing publications and historical BBA fixture ready."
