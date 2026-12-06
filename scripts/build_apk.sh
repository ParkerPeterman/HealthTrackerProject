#!/usr/bin/env bash
# J6: build the signed release APK and publish it for the homelab to serve at /downloads/.
#
#   scripts/build_apk.sh                # build, sign, copy to data/apk/, write version.json
#   scripts/build_apk.sh --new-keystore # first time only: make the signing key (then back it up!)
#
# The signing key and its passwords live in ~/.config/healthtracker/ (keystore.jks and
# keystore.properties, mode 600), never in the repo. Losing the key means the phone can't
# update the app in place: back it up (README > Android app > Signing key).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export JAVA_HOME="${JAVA_HOME:-$HOME/Android/jdk}"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/Android/sdk}"
export PATH="$JAVA_HOME/bin:$PATH"
CONF="${XDG_CONFIG_HOME:-$HOME/.config}/healthtracker"
PROPS="${HT_KEYSTORE_PROPERTIES:-$CONF/keystore.properties}"
OUT="${HT_APK_OUT:-$ROOT/data/apk}"

if [ "${1:-}" = "--new-keystore" ]; then
  [ -f "$CONF/keystore.jks" ] && { echo "$CONF/keystore.jks already exists; not overwriting"; exit 1; }
  mkdir -p "$CONF" && chmod 700 "$CONF"
  read -r -s -p "Keystore password (6+ characters): " PW; echo
  "$JAVA_HOME/bin/keytool" -genkeypair -keystore "$CONF/keystore.jks" -alias healthtracker -keyalg RSA -keysize 4096 \
    -validity 36500 -storepass "$PW" -keypass "$PW" -dname "CN=Training Log"
  umask 077
  printf 'storeFile=%s\nstorePassword=%s\nkeyAlias=healthtracker\nkeyPassword=%s\n' "$CONF/keystore.jks" "$PW" "$PW" > "$PROPS"
  chmod 600 "$CONF/keystore.jks" "$PROPS"
  echo "Made $CONF/keystore.jks. Back it up now, with keystore.properties, somewhere off this machine."
  exit 0
fi
[ -f "$PROPS" ] || { echo "No signing key yet: run scripts/build_apk.sh --new-keystore first"; exit 1; }

cd "$ROOT/web"
npm run build
npx cap sync android
cd android
echo "sdk.dir=$ANDROID_HOME" > local.properties
./gradlew --no-daemon -q assembleRelease
APK="app/build/outputs/apk/release/app-release.apk"
[ -f "$APK" ] || { echo "release APK missing (is the signing config right?)"; exit 1; }
BT="$(ls -d "$ANDROID_HOME"/build-tools/* | sort -V | tail -n1)"
"$BT/apksigner" verify --print-certs "$APK" | head -n2

NAME="$("$ANDROID_HOME"/cmdline-tools/latest/bin/apkanalyzer manifest version-name "$APK")"
CODE="$("$ANDROID_HOME"/cmdline-tools/latest/bin/apkanalyzer manifest version-code "$APK")"
mkdir -p "$OUT"
FILE="training-log-$NAME.apk"
cp "$APK" "$OUT/$FILE"
SHA="$(sha256sum "$OUT/$FILE" | cut -d' ' -f1)"
python3 - "$OUT/version.json" "$FILE" "$NAME" "$CODE" "$SHA" <<'PY'
import json, sys, datetime
path, file, name, code, sha = sys.argv[1:6]
json.dump({"file": file, "version_name": name, "version_code": int(code), "sha256": sha,
           "built_at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")}, open(path, "w"), indent=2)
PY
ls -1t "$OUT"/training-log-*.apk | tail -n +4 | xargs -r rm -f   # keep the last three
echo "Published $FILE (version code $CODE) to $OUT; the API serves it at /downloads/"
