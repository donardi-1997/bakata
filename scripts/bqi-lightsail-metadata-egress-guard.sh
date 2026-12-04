#!/usr/bin/env bash
# Block Docker containers on the QA provider-egress bridge from AWS link-local
# metadata without restricting public provider API connectivity.
set -Eeuo pipefail

[[ $EUID == 0 ]]

network=bakata-qa-egress
network_id=$(docker network inspect --format '{{.Id}}' "$network")
subnet=$(docker network inspect --format '{{(index .IPAM.Config 0).Subnet}}' "$network")
internal=$(docker network inspect --format '{{.Internal}}' "$network")
[[ $network_id =~ ^[0-9a-f]{64}$ ]]
[[ $subnet == 172.18.0.0/16 && $internal == false ]]

bridge="br-${network_id:0:12}"
ip link show dev "$bridge" >/dev/null
iptables -w 5 -S DOCKER-USER >/dev/null

if ! iptables -w 5 -C DOCKER-USER -i "$bridge" -d 169.254.0.0/16 -j DROP 2>/dev/null; then
  iptables -w 5 -I DOCKER-USER 1 -i "$bridge" -d 169.254.0.0/16 -j DROP
fi
if ! iptables -w 5 -C DOCKER-USER -o "$bridge" -s 169.254.0.0/16 -j DROP 2>/dev/null; then
  iptables -w 5 -I DOCKER-USER 1 -o "$bridge" -s 169.254.0.0/16 -j DROP
fi

iptables -w 5 -C DOCKER-USER -i "$bridge" -d 169.254.0.0/16 -j DROP
iptables -w 5 -C DOCKER-USER -o "$bridge" -s 169.254.0.0/16 -j DROP
printf 'QA metadata/link-local block active on %s; public egress unchanged.\n' "$bridge"
