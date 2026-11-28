#!/bin/bash
# Bauwagen OS – Installation auf dem Raspberry Pi
#
# Aufruf (im Ordner des Projekts):   sudo ./install.sh
# Kann beliebig oft ausgeführt werden, z. B. auch für Updates.
#
# Optional:  sudo NAME="Bauwagen" CARD=Headphones ./install.sh
#   NAME  – so heißt der Lautsprecher in Spotify und AirPlay
#   CARD  – ALSA-Soundkarte (Standard: USB-Soundkarte, sonst Klinke)

set -euo pipefail

GO_LIBRESPOT_VERSION="v0.10.7"
PREFIX="/opt/bauwagen"
STATE="/var/lib/bauwagen"
CONF_DIR="/etc/bauwagen"
CONF="$CONF_DIR/bauwagen.conf"
SRC="$(cd "$(dirname "$0")" && pwd)"

say()  { printf '\n\033[1;33m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;31m!!  %s\033[0m\n' "$*"; }

if [ "$(id -u)" -ne 0 ]; then
  echo "Bitte mit sudo starten:  sudo ./install.sh"
  exit 1
fi

# Vorhandene Einstellungen übernehmen (bei erneutem Ausführen).
# Was beim Aufruf mitgegeben wird (NAME=..., CARD=...), hat Vorrang.
ARG_NAME="${NAME:-}"; ARG_CARD="${CARD:-}"; ARG_MAX="${MAX_VOLUME:-}"; ARG_PORT="${PORT:-}"
if [ -f "$CONF" ]; then
  # shellcheck disable=SC1090
  . "$CONF"
fi
NAME="${ARG_NAME:-${NAME:-Bauwagen}}"
CARD="${ARG_CARD:-${ALSA_CARD:-}}"
MAX_VOLUME="${ARG_MAX:-${MAX_VOLUME:-100}}"
PORT="${ARG_PORT:-${PORT:-80}}"

# ---------------------------------------------------------------------------
say "Pakete installieren"
# ---------------------------------------------------------------------------
apt-get update
DEBIAN_FRONTEND=noninteractive apt-get install -y \
  python3 alsa-utils curl ca-certificates avahi-daemon shairport-sync \
  bluez python3-cryptography python3-venv
# Bluetooth-Bibliothek fürs Licht: am liebsten aus Debian, sonst per pip (s. u.)
DEBIAN_FRONTEND=noninteractive apt-get install -y python3-bleak 2>/dev/null || true

# ---------------------------------------------------------------------------
say "Benutzer und Ordner anlegen"
# ---------------------------------------------------------------------------
if ! id bauwagen >/dev/null 2>&1; then
  useradd --system --home-dir "$STATE" --shell /usr/sbin/nologin --groups audio bauwagen
fi
install -d -o bauwagen -g audio "$STATE" "$STATE/spotify" "$STATE/cache"
install -d "$PREFIX" "$PREFIX/bin" "$PREFIX/go-librespot" "$CONF_DIR"
getent group bluetooth >/dev/null && usermod -aG bluetooth bauwagen

# ---------------------------------------------------------------------------
say "Bluetooth fürs Licht vorbereiten"
# ---------------------------------------------------------------------------
PYTHON=/usr/bin/python3
if ! python3 -c 'import bleak, cryptography' 2>/dev/null; then
  if [ ! -x "$PREFIX/venv/bin/python3" ]; then
    python3 -m venv --system-site-packages "$PREFIX/venv"
  fi
  "$PREFIX/venv/bin/pip" install --quiet --upgrade "bleak>=0.21"
  PYTHON="$PREFIX/venv/bin/python3"
fi
echo "Python fürs Bedienfeld: $PYTHON"
rfkill unblock bluetooth 2>/dev/null || true
if [ -f /etc/bluetooth/main.conf ]; then
  # Bluetooth nach jedem Start automatisch einschalten
  if grep -qE '^#?AutoEnable=' /etc/bluetooth/main.conf; then
    sed -i -E 's/^#?AutoEnable=.*/AutoEnable=true/' /etc/bluetooth/main.conf
  else
    printf '\n[Policy]\nAutoEnable=true\n' >> /etc/bluetooth/main.conf
  fi
fi
systemctl enable bluetooth >/dev/null 2>&1 || true
systemctl restart bluetooth 2>/dev/null || true

# ---------------------------------------------------------------------------
say "Spotify Connect (go-librespot $GO_LIBRESPOT_VERSION) herunterladen"
# ---------------------------------------------------------------------------
case "$(dpkg --print-architecture)" in
  arm64) ASSET="go-librespot_linux_arm64.tar.gz" ;;
  armhf) ASSET="go-librespot_linux_armv6_rpi.tar.gz" ;;
  amd64) ASSET="go-librespot_linux_x86_64.tar.gz" ;;
  *) warn "Unbekannte Architektur: $(dpkg --print-architecture)"; exit 1 ;;
esac
CURRENT="$(cat "$PREFIX/go-librespot/VERSION" 2>/dev/null || true)"
if [ "$CURRENT" != "$GO_LIBRESPOT_VERSION/$ASSET" ]; then
  TMP="$(mktemp -d)"
  curl -fL --retry 3 -o "$TMP/gl.tar.gz" \
    "https://github.com/devgianlu/go-librespot/releases/download/$GO_LIBRESPOT_VERSION/$ASSET"
  tar -xzf "$TMP/gl.tar.gz" -C "$TMP"
  install -m 0755 "$TMP/go-librespot" "$PREFIX/go-librespot/go-librespot"
  echo "$GO_LIBRESPOT_VERSION/$ASSET" > "$PREFIX/go-librespot/VERSION"
  rm -rf "$TMP"
else
  echo "schon aktuell"
fi

# ---------------------------------------------------------------------------
say "Soundkarte suchen"
# ---------------------------------------------------------------------------
card_ids() { sed -n 's/^ *[0-9]* \[\([^ ]*\) *\]:.*/\1/p' /proc/asound/cards; }
if [ -z "${CARD:-}" ] || ! card_ids | grep -qx "$CARD"; then
  CARD=""
  # 1. USB-Soundkarte (klingt deutlich besser als die Klinke des Pi)
  CARD="$(grep -i 'usb' /proc/asound/cards | sed -n 's/^ *[0-9]* \[\([^ ]*\) *\]:.*/\1/p' | head -n1 || true)"
  # 2. Kopfhörerbuchse des Pi
  [ -z "$CARD" ] && card_ids | grep -qx Headphones && CARD="Headphones"
  # 3. sonst irgendeine Karte, die kein HDMI ist
  [ -z "$CARD" ] && CARD="$(card_ids | grep -vi hdmi | head -n1 || true)"
fi
if [ -z "$CARD" ]; then
  warn "Keine Soundkarte gefunden! Ist der Audio-Ausgang aktiviert (dtparam=audio=on)?"
  exit 1
fi
echo "Soundkarte: $CARD"

ALSA_CONTROL=""
for c in PCM Master Speaker Headphone Digital; do
  if amixer -c "$CARD" sget "$c" 2>/dev/null | grep -q 'Playback.*%'; then
    ALSA_CONTROL="$c"; break
  fi
done
if [ -z "$ALSA_CONTROL" ]; then
  ALSA_CONTROL="$(amixer -c "$CARD" scontrols 2>/dev/null | sed -n "s/^Simple mixer control '\([^']*\)'.*/\1/p" | head -n1 || true)"
fi
echo "Lautstärkeregler: ${ALSA_CONTROL:-keiner gefunden}"

# ---------------------------------------------------------------------------
say "Dateien kopieren"
# ---------------------------------------------------------------------------
rm -rf "$PREFIX/panel"
cp -r "$SRC/panel" "$PREFIX/panel"
install -m 0755 "$SRC/bin/airplay-hook" "$PREFIX/bin/airplay-hook"
install -m 0755 "$SRC/bin/licht" /usr/local/bin/licht

# Licht-Netz übernehmen, falls der Export schon im Home-Ordner liegt
HOME_MESH="$(getent passwd "${SUDO_USER:-pi}" | cut -d: -f6)/mesh.json"
if [ ! -f "$CONF_DIR/mesh.json" ] && [ -f "$HOME_MESH" ]; then
  install -m 0640 -o root -g bauwagen "$HOME_MESH" "$CONF_DIR/mesh.json"
  echo "Licht-Netz übernommen aus $HOME_MESH"
fi
[ -f "$CONF_DIR/mesh.json" ] && chown root:bauwagen "$CONF_DIR/mesh.json" && chmod 0640 "$CONF_DIR/mesh.json"

cat > "$CONF" <<EOF
# Bauwagen OS – Einstellungen. Nach Änderungen:  sudo ./install.sh
NAME="$NAME"
PORT=$PORT
ALSA_CARD=$CARD
ALSA_CONTROL=$ALSA_CONTROL
# Obergrenze für die Gesamtlautstärke in Prozent (z. B. 80 gegen Ärger mit den Nachbarn)
MAX_VOLUME=$MAX_VOLUME
EOF

render() {  # Vorlage mit Platzhaltern füllen
  sed -e "s|@NAME@|$NAME|g" -e "s|@CARD@|$CARD|g" -e "s|@PREFIX@|$PREFIX|g" "$1"
}

if [ -f /etc/asound.conf ] && ! grep -q 'Bauwagen OS' /etc/asound.conf; then
  cp /etc/asound.conf /etc/asound.conf.orig
fi
render "$SRC/system/asound.conf.in" > /etc/asound.conf

render "$SRC/system/go-librespot.yml.in" > "$STATE/spotify/config.yml"
chown -R bauwagen:audio "$STATE"

if [ -f /etc/shairport-sync.conf ] && ! grep -q 'Bauwagen OS' /etc/shairport-sync.conf; then
  cp /etc/shairport-sync.conf /etc/shairport-sync.conf.orig
fi
render "$SRC/system/shairport-sync.conf.in" > /etc/shairport-sync.conf

install -m 0644 "$SRC/system/bauwagen-spotify.service" /etc/systemd/system/
sed -e "s|@PYTHON@|$PYTHON|g" "$SRC/system/bauwagen-panel.service" > /etc/systemd/system/bauwagen-panel.service

# WLAN-Stromsparen aus: sonst reagiert das Bedienfeld manchmal träge.
if [ -d /etc/NetworkManager/conf.d ]; then
  printf '[connection]\nwifi.powersave = 2\n' > /etc/NetworkManager/conf.d/bauwagen-wifi.conf
fi

# Startlautstärke, falls noch nie gesetzt
if [ -n "$ALSA_CONTROL" ]; then
  amixer -M -c "$CARD" sset "$ALSA_CONTROL" 60% >/dev/null 2>&1 || true
  alsactl store >/dev/null 2>&1 || true
fi

# ---------------------------------------------------------------------------
say "Dienste starten"
# ---------------------------------------------------------------------------
systemctl daemon-reload
systemctl enable avahi-daemon shairport-sync bauwagen-spotify bauwagen-panel
systemctl restart avahi-daemon
systemctl restart shairport-sync bauwagen-spotify bauwagen-panel

sleep 3
IP="$(hostname -I | awk '{print $1}')"
URL_PORT=""
[ "$PORT" != "80" ] && URL_PORT=":$PORT"

say "Fertig!"
cat <<EOF

  Bedienfeld fürs iPad (in Safari öffnen):
      http://$(hostname).local$URL_PORT
      http://$IP$URL_PORT          (falls .local nicht klappt)

  Lautsprecher-Name in Spotify und AirPlay:  $NAME
  Soundkarte: $CARD   Regler: ${ALSA_CONTROL:-–}

  Nächster Schritt: Bedienfeld öffnen und den Spotify-Code
  unter spotify.com/pair eingeben (einmalig).

  Status prüfen:  systemctl status bauwagen-spotify bauwagen-panel shairport-sync
EOF
