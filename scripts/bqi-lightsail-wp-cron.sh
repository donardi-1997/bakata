#!/usr/bin/env bash
# Run due WordPress cron events only in the named Lightsail QA project.
set -Eeuo pipefail

[[ $EUID == 0 ]] || {
  echo 'Must run as root.' >&2
  exit 2
}

mapfile -t containers < <(
  docker ps \
    --filter 'label=com.docker.compose.project=bakata-lightsail-qa' \
    --filter 'label=com.docker.compose.service=wordpress' \
    --format '{{.ID}}'
)
[[ ${#containers[@]} == 1 && ${containers[0]} =~ ^[0-9a-f]+$ ]] || {
  echo 'Expected exactly one running Bakatá Lightsail QA WordPress container.' >&2
  exit 1
}
container=${containers[0]}

# DISABLE_WP_CRON suppresses opportunistic HTTP spawning, not direct execution
# of wp-cron.php. Check the immutable site identity before processing any jobs.
docker exec --user 33:33 "$container" php -r '
  error_reporting(0);
  require "/var/www/html/wp-load.php";
  if (wp_get_environment_type() !== "staging"
      || get_option("siteurl") !== "https://qa.bakata.store") {
      fwrite(STDERR, "Refusing cron outside Bakatá QA.\n");
      exit(1);
  }
'
docker exec --user 33:33 "$container" php -f /var/www/html/wp-cron.php
