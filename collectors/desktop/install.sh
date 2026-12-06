#!/usr/bin/env bash
# Desktop/laptop screen-usage collector (I3). Idempotent: run it again to upgrade or repair.
#
# Installs, all in user space (no sudo):
#   - aw-server-rust (ActivityWatch's server) on 127.0.0.1:5600
#   - awatcher: the focused window and input idleness on Wayland (KDE via its built-in KWin
#     script; GNOME needs the "Focused Window D-Bus" extension) and X11
#   - media_watch.py: media playback and gamepad play keep a span active (the idle exceptions)
#   - aw_push.py every 5 minutes (systemd timer, Persistent=true) to the tracker's API
# and asks once for the API URL and this device's token (`healthtracker device add <name>
# --kind desktop|laptop` prints it). They are stored mode 600 in ~/.config/healthtracker/.
#
# One manual step: install the ActivityWatch browser extension (aw-watcher-web) in each browser
# for per-site time. Without it a browser counts as "browser". Only the domain is ever sent.
set -euo pipefail

AW_VERSION="${AW_VERSION:-v0.14.3}"
AWATCHER_VERSION="${AWATCHER_VERSION:-v0.4.0}"
AW_SHA256="${AW_SHA256:-}"              # optional: pin the downloads
AWATCHER_SHA256="${AWATCHER_SHA256:-}"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
OPT="$HOME/.local/opt"
SHARE="$HOME/.local/share/healthtracker-collector"
CONF_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/healthtracker"
CONF="$CONF_DIR/collector.json"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

say() { printf '\033[1m%s\033[0m\n' "$*"; }
need() { command -v "$1" >/dev/null 2>&1 || { echo "missing: $1 (sudo apt-get install -y $2)"; exit 1; }; }

[ "$(uname -m)" = "x86_64" ] || { echo "only x86_64 builds are published"; exit 1; }
need curl curl; need unzip unzip; need python3 python3; need gdbus libglib2.0-bin
[ -n "${HT_NO_SYSTEMD:-}" ] || need systemctl systemd
mkdir -p "$OPT" "$SHARE" "$CONF_DIR" "$UNITS"
chmod 700 "$CONF_DIR"

fetch() {  # url dest [sha256]
  local tmp; tmp="$(mktemp)"
  curl -fsSL --retry 3 -o "$tmp" "$1"
  if [ -n "${3:-}" ]; then echo "$3  $tmp" | sha256sum -c - >/dev/null || { echo "checksum mismatch for $1"; exit 1; }; fi
  mv "$tmp" "$2"
}

# ---------------------------------------------------------------- aw-server-rust
if [ ! -f "$OPT/activitywatch/.version" ] || [ "$(cat "$OPT/activitywatch/.version")" != "$AW_VERSION" ]; then
  say "Installing ActivityWatch $AW_VERSION (server only)"
  zip="$(mktemp --suffix=.zip)"
  fetch "https://github.com/ActivityWatch/activitywatch/releases/download/$AW_VERSION/activitywatch-$AW_VERSION-linux-x86_64.zip" "$zip" "$AW_SHA256"
  rm -rf "$OPT/activitywatch.new" && mkdir -p "$OPT/activitywatch.new"
  unzip -q "$zip" -d "$OPT/activitywatch.new" && rm -f "$zip"
  rm -rf "$OPT/activitywatch" && mv "$OPT/activitywatch.new" "$OPT/activitywatch"
  echo "$AW_VERSION" > "$OPT/activitywatch/.version"
fi
AW_SERVER="$(find "$OPT/activitywatch" -type f -name aw-server-rust -perm -u+x | head -n1)"
[ -n "$AW_SERVER" ] || { echo "aw-server-rust not found in the ActivityWatch archive"; exit 1; }

# ---------------------------------------------------------------- awatcher (ActivityWatch module build)
if [ ! -f "$OPT/awatcher/.version" ] || [ "$(cat "$OPT/awatcher/.version")" != "$AWATCHER_VERSION" ]; then
  say "Installing awatcher $AWATCHER_VERSION"
  zip="$(mktemp --suffix=.zip)"
  fetch "https://github.com/2e3s/awatcher/releases/download/$AWATCHER_VERSION/aw-awatcher.zip" "$zip" "$AWATCHER_SHA256"
  rm -rf "$OPT/awatcher" && mkdir -p "$OPT/awatcher"
  unzip -q "$zip" -d "$OPT/awatcher" && rm -f "$zip"
  echo "$AWATCHER_VERSION" > "$OPT/awatcher/.version"
fi
AWATCHER="$(find "$OPT/awatcher" -type f -name 'aw-awatcher*' | head -n1)"
[ -n "$AWATCHER" ] || AWATCHER="$(find "$OPT/awatcher" -type f -name 'awatcher*' | head -n1)"
[ -n "$AWATCHER" ] || { echo "awatcher binary not found in the archive"; exit 1; }
chmod +x "$AWATCHER"

# ---------------------------------------------------------------- the API URL and token (asked once)
if [ ! -s "$CONF" ]; then
  say "Connect this computer to the tracker"
  read -r -p "API URL (e.g. https://homelab.your-tailnet.ts.net): " API_URL
  read -r -s -p "Device token (from: healthtracker device add <name> --kind desktop|laptop): " TOKEN; echo
  umask 077
  python3 - "$CONF" "$API_URL" "$TOKEN" <<'PY'
import json, sys
path, url, token = sys.argv[1:4]
json.dump({"api_url": url.rstrip("/"), "token": token.strip()}, open(path, "w"))
PY
fi
chmod 600 "$CONF"
API_URL="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["api_url"])' "$CONF")"
IDLE_MIN="$(python3 - "$CONF" <<'PY'
import json, sys, urllib.request
cfg = json.load(open(sys.argv[1]))
req = urllib.request.Request(cfg["api_url"] + "/api/screen/settings", headers={"Authorization": "Bearer " + cfg["token"]})
try:
    print(int(json.load(urllib.request.urlopen(req, timeout=15))["idle_minutes"]))
except Exception as exc:  # offline or a bad token: say so, keep the default
    print(f"warning: could not reach {cfg['api_url']} ({exc}); using 5 minutes", file=sys.stderr)
    print(5)
PY
)"
say "Idle after $IDLE_MIN minutes without input (counted from the last input)"

# ---------------------------------------------------------------- awatcher config
mkdir -p "$HOME/.config/awatcher"
cat > "$HOME/.config/awatcher/config.toml" <<TOML
# Written by healthtracker collectors/desktop/install.sh; rerun it to change.
[server]
port = 5600
host = "127.0.0.1"

[awatcher]
idle-timeout-seconds = $((IDLE_MIN * 60))
poll-time-idle-seconds = 4
poll-time-window-seconds = 1
TOML

# ---------------------------------------------------------------- the push and watcher scripts
install -m 755 "$HERE/aw_push.py" "$SHARE/aw_push.py"
install -m 755 "$HERE/media_watch.py" "$SHARE/media_watch.py"

# ---------------------------------------------------------------- systemd user units
cat > "$UNITS/aw-server.service" <<UNIT
[Unit]
Description=ActivityWatch server (local only)
After=default.target

[Service]
ExecStart=$AW_SERVER --host 127.0.0.1 --port 5600
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
UNIT

cat > "$UNITS/awatcher.service" <<UNIT
[Unit]
Description=awatcher: focused window and idle state for ActivityWatch
Requires=aw-server.service
After=aw-server.service graphical-session.target
PartOf=graphical-session.target

[Service]
ExecStart=$AWATCHER
Restart=on-failure
RestartSec=15

[Install]
WantedBy=graphical-session.target
UNIT

cat > "$UNITS/ht-media-watch.service" <<UNIT
[Unit]
Description=Health tracker: media playback and gamepad keep screen time active
Requires=aw-server.service
After=aw-server.service graphical-session.target
PartOf=graphical-session.target

[Service]
ExecStart=/usr/bin/env python3 $SHARE/media_watch.py
Restart=on-failure
RestartSec=15

[Install]
WantedBy=graphical-session.target
UNIT

cat > "$UNITS/aw-push.service" <<UNIT
[Unit]
Description=Health tracker: send screen usage to $API_URL
After=aw-server.service network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/env python3 $SHARE/aw_push.py
SuccessExitStatus=75
UNIT

cat > "$UNITS/aw-push.timer" <<UNIT
[Unit]
Description=Send screen usage every 5 minutes

[Timer]
OnBootSec=2min
OnUnitActiveSec=5min
Persistent=true

[Install]
WantedBy=timers.target
UNIT

if [ -n "${HT_NO_SYSTEMD:-}" ]; then  # test runs: write everything, start nothing
  say "Units written to $UNITS (HT_NO_SYSTEMD set: not enabled)"
  exit 0
fi
systemctl --user daemon-reload
systemctl --user enable --now aw-server.service
systemctl --user enable --now awatcher.service ht-media-watch.service || \
  echo "awatcher/media watcher will start with the next graphical login"
systemctl --user enable --now aw-push.timer

say "Done."
cat <<'NOTE'
Check it:   systemctl --user status aw-server awatcher ht-media-watch aw-push.timer
            python3 ~/.local/share/healthtracker-collector/aw_push.py --dry-run
GNOME only: install the "Focused Window D-Bus" extension (extensions.gnome.org/extension/5592),
            or awatcher can't see the focused window on Wayland.
Browsers:   install the ActivityWatch extension (aw-watcher-web) from the Firefox / Chrome add-on
            store for per-site time. Only the site's domain leaves this computer.
NOTE
