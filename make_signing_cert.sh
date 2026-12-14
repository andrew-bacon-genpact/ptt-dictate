#!/bin/bash
# One-time: create a local code-signing certificate so rebuilds of PTT Dictate.app keep
# their macOS permissions (Accessibility, Microphone, Input Monitoring).
#
# With ad-hoc signing every build has a new identity and macOS forgets the permissions.
# Signed with this certificate, the app's identity is "local.ptt-dictate signed by this
# certificate", which stays the same across rebuilds.
#
# Everything lives in ~/.ptt-dictate-signing: its own keychain (not your login keychain)
# with a random password stored beside it, so signing never prompts for your Mac password.
# The certificate is self-signed and only means something on this Mac.
set -euo pipefail

DIR="$HOME/.ptt-dictate-signing"
KC="$DIR/signing.keychain-db"
NAME="PTT Dictate Local Signing"

if [ -f "$KC" ]; then
  echo "Already set up: $KC"
  exit 0
fi

mkdir -p "$DIR"
chmod 700 "$DIR"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

KCPASS="$(openssl rand -hex 24)"
P12PASS="$(openssl rand -hex 24)"
printf '%s' "$KCPASS" > "$DIR/keychain-password"
chmod 600 "$DIR/keychain-password"

cat > "$TMP/cert.cnf" <<CNF
[req]
distinguished_name = dn
x509_extensions = ext
prompt = no
[dn]
CN = $NAME
[ext]
basicConstraints = critical, CA:false
keyUsage = critical, digitalSignature
extendedKeyUsage = critical, codeSigning
CNF

# macOS's own LibreSSL writes a .p12 that `security import` can read.
/usr/bin/openssl req -x509 -newkey rsa:2048 -nodes -days 3650 \
  -config "$TMP/cert.cnf" -keyout "$TMP/key.pem" -out "$DIR/cert.pem"
/usr/bin/openssl pkcs12 -export -inkey "$TMP/key.pem" -in "$DIR/cert.pem" \
  -name "$NAME" -out "$TMP/id.p12" -passout "pass:$P12PASS"

security create-keychain -p "$KCPASS" "$KC"
security set-keychain-settings "$KC"            # never auto-lock
security unlock-keychain -p "$KCPASS" "$KC"
security import "$TMP/id.p12" -k "$KC" -P "$P12PASS" -T /usr/bin/codesign >/dev/null
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$KCPASS" "$KC" >/dev/null

echo "Created $NAME in $KC"
