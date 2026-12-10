#!/usr/bin/env bash
source "$(dirname "$0")/lib.sh"
load_config
if [ -z "${CF_TUNNEL_TOKEN:-}" ]; then
  echo "CF_TUNNEL_TOKEN пуст — туннель не запускаю. Заполни config.env и выполни ./ctl.sh restart tunnel"
  exec sleep infinity
fi
exec cloudflared tunnel --no-autoupdate --protocol http2 run --token "$CF_TUNNEL_TOKEN"
