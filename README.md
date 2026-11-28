# Bauwagen OS

Eine Musikanlage für den Bauwagen aus einem **Raspberry Pi 3B** und einem
**alten iPad als Touch-Bedienfeld**.

![Bedienfeld auf dem iPad](docs/bedienfeld.png)

| Was | Wie |
| --- | --- |
| **Spotify** | Der Pi erscheint als Lautsprecher **„Bauwagen“** in der Spotify-App (Spotify Connect). Das iPad kann zusätzlich Playlists direkt starten. |
| **Apple Music** | Vom iPhone per **AirPlay** auf „Bauwagen“ streamen. |
| **iPad** | Zeigt, was gerade läuft: Cover, Play/Pause/Skip, Gesamtlautstärke, Playlists, Uhr. Läuft im Safari von iOS 10 (iPad 4), ohne Jailbreak und ohne App. |

Das iPad spielt die Musik nicht selbst ab, es ist nur die Fernbedienung.
Die Musik kommt aus dem Pi, und der hängt am Verstärker.

```
  Handy (Spotify / Apple Music)        iPad (Bedienfeld im Safari)
              │  WLAN                          │  WLAN
              ▼                                ▼
        ┌────────────────────────────────────────────┐
        │  Raspberry Pi 3B   „bauwagen“               │
        │   • Spotify Connect   (go-librespot)        │
        │   • AirPlay           (shairport-sync)      │
        │   • Bedienfeld        (panel/server.py)     │
        └───────────────┬────────────────────────────┘
                        │ Klinke oder USB-Soundkarte
                        ▼
              Verstärker innen + außen
```

### Reicht das Richtfunk-Internet?

Ja, locker. Spotify braucht hier mit 160 kbit/s etwa **0,16 Mbit/s**, also
rund ein Zweihundertstel eurer 30 Mbit/s. Außerdem speichert der Pi
gehörte Titel (bis 2 GB) auf der SD-Karte, Wiederholungen kosten also gar
nichts mehr. Bei AirPlay lädt das Handy die Musik, der Pi bekommt sie nur
im WLAN weitergereicht.

---

## Was ihr braucht

- Raspberry Pi 3B mit Netzteil (5 V / 2,5 A)
- microSD-Karte, mindestens 16 GB
- Klinkenkabel 3,5 mm → zu eurem Verstärker (Cinch oder Klinke, je nach Eingang)
- **Empfohlen:** eine kleine USB-Soundkarte (ca. 10 €). Die Klinke des Pi 3B
  rauscht hörbar, eine USB-Soundkarte klingt deutlich besser. Das Skript
  erkennt sie automatisch.
- Wenn möglich ein LAN-Kabel zum Router, sonst geht auch das WLAN des Pi

## 1. SD-Karte vorbereiten (am Rechner)

1. **Raspberry Pi Imager** installieren: <https://www.raspberrypi.com/software/>
2. Gerät: *Raspberry Pi 3*. Betriebssystem: **Raspberry Pi OS Lite (64-bit)**
   (unter „Raspberry Pi OS (other)“). Die Lite-Version ohne Desktop ist
   wichtig, sonst blockiert der Desktop die Soundkarte.
3. Bei „Einstellungen bearbeiten“ eintragen:
   - Hostname: **`bauwagen`**
   - Benutzername und Passwort frei wählen
   - WLAN: Name und Passwort eures Bauwagen-WLANs, Land **DE**
   - Reiter *Dienste*: **SSH aktivieren**
4. Schreiben, Karte in den Pi, Pi einschalten und 2–3 Minuten warten.

## 2. Bauwagen OS installieren (einmalig)

Vom Rechner im selben WLAN per SSH auf den Pi (Windows: PowerShell, Mac: Terminal):

```bash
ssh deinname@bauwagen.local
```

Dann auf dem Pi:

```bash
sudo apt-get install -y git
git clone https://github.com/simson861/bauwagen_os.git
cd bauwagen_os
sudo ./install.sh
```

> Ist das GitHub-Repo privat, kopiert den Ordner stattdessen per USB-Stick
> oder `scp -r bauwagen_os deinname@bauwagen.local:` auf den Pi.

Am Ende zeigt das Skript die Adresse des Bedienfelds an, normalerweise
**http://bauwagen.local**.

Andere Namen oder eine Lautstärke-Obergrenze, z. B. wegen der Nachbarn:

```bash
sudo NAME="Bauwagen" MAX_VOLUME=80 ./install.sh
```

Die Einstellungen stehen danach in `/etc/bauwagen/bauwagen.conf`.

## 3. Spotify einmalig koppeln

Bedienfeld im Browser öffnen (iPad oder Handy). Dort steht ein Code:

![Koppeln](docs/koppeln.png)

Am Handy **spotify.com/pair** öffnen, den Code eingeben und bestätigen.
Spotify Premium ist dafür nötig. Am besten nehmt ihr ein gemeinsames
Bauwagen-Konto. Danach zeigt das iPad die Playlists dieses Kontos an und
kann sie direkt starten.

Unabhängig davon kann jeder im WLAN in seiner eigenen Spotify-App unten auf
das Lautsprecher-Symbol tippen und **„Bauwagen“** wählen.

## 4. iPad als Bedienfeld einrichten

1. iPad ins Bauwagen-WLAN bringen.
2. **Safari** öffnen und `http://bauwagen.local` eingeben.
3. Teilen-Symbol, dann **„Zum Home-Bildschirm“**. Es erscheint ein
   Bauwagen-Symbol, das das Bedienfeld im Vollbild öffnet, wie eine App.
4. *Einstellungen → Anzeige & Helligkeit → Automatische Sperre → **Nie***
5. Optional als Sperre für neugierige Finger:
   *Einstellungen → Allgemein → Bedienungshilfen → **Geführter Zugriff***
   einschalten. Dann im Bedienfeld dreimal die Home-Taste drücken, und das
   iPad kommt aus dem Bedienfeld nicht mehr raus.
6. iPad dauerhaft ans Ladekabel und am besten an die Wand.

## Apple Music

Apple Music lässt sich auf dem Pi nicht direkt abspielen, weil Apple dafür
nichts anbietet. Über **AirPlay** geht es trotzdem: Am iPhone im
Kontrollzentrum auf das AirPlay-Symbol tippen und **„Bauwagen“** wählen.
Das Bedienfeld zeigt dann „AirPlay läuft“, und Spotify pausiert automatisch.

## Licht (Aigostar MESH-Lampen)

Die Deckenlampen funken per **Bluetooth Mesh**. Der Pi steuert sie direkt,
ohne Internet und ohne AigoSmart-App:

1. Lampe in der AigoSmart-App entfernen (setzt sie zurück).
2. In der App **nRF Mesh** (Nordic Semiconductor) aufnehmen: Network → „+“ →
   Lampe → Identify → Provision → **No OOB**. Danach **sofort** Application
   Key hinzufügen und an die Modelle OnOff, Lightness, CTL, CTL Temperature
   und HSL binden. Sonst setzt sich die Lampe nach kurzer Zeit selbst zurück.
3. nRF Mesh → Settings → Export, Datei nach `~/mesh.json` auf den Pi kopieren
   und `sudo licht import ~/mesh.json` (oder `sudo ./install.sh`).
4. In nRF Mesh unter *Proxy* „Automatic Connection“ ausschalten.

Steuern im Terminal:

```bash
licht                 # Liste
licht an | aus        # alle
licht hell 40 2       # Lampe Nr. 2 auf 40 %
licht weiss 2700      # warmweiß
licht farbe blau      # rot, orange, gelb, gruen, tuerkis, blau, lila, pink, ff8800
```

Nach jeder neu aufgenommenen Lampe den Export wiederholen und neu importieren.

## Bedienung

- **Lautstärke** auf dem iPad = Gesamtlautstärke des Pi. Die Lautstärke
  am Handy (Spotify bzw. AirPlay) wirkt zusätzlich.
- **Innen/außen** regelt ihr weiter an den beiden Verstärkern.
- **Zufall** vor dem Antippen einer Playlist einschalten, dann beginnt sie
  an zufälliger Stelle.

## Wenn was nicht geht

| Problem | Lösung |
| --- | --- |
| `bauwagen.local` wird nicht gefunden | Die IP-Adresse nehmen, die `install.sh` am Ende anzeigt (oder im Router nachsehen). |
| Bedienfeld sagt „nicht erreichbar“ | Pi an? Gleiches WLAN? `sudo systemctl status bauwagen-panel` |
| „Bauwagen“ fehlt in Spotify | `sudo systemctl restart bauwagen-spotify`, Handy im selben WLAN? |
| Kein Ton | Kabel prüfen, Lautstärke im Bedienfeld hoch, `speaker-test -c2 -t wav` testen. |
| Rauschen | USB-Soundkarte benutzen und `sudo ./install.sh` erneut ausführen. |
| Logs ansehen | `journalctl -u bauwagen-spotify -u bauwagen-panel -u shairport-sync -f` |

Update: im Ordner `git pull` und dann `sudo ./install.sh`.

---

## Technik (für Bastler)

| Datei | Zweck |
| --- | --- |
| `install.sh` | Installiert alles, erkennt die Soundkarte, richtet die Dienste ein |
| `panel/server.py` | Kleiner Webserver (nur Python-Standardbibliothek): liefert das Bedienfeld aus, leitet Befehle an go-librespot weiter, regelt die ALSA-Lautstärke |
| `panel/web/` | Bedienfeld, **nur ES5-JavaScript** wegen Safari 10 auf dem iPad 4 |
| `bin/airplay-hook` | Wird von shairport-sync bei AirPlay-Start/-Ende aufgerufen |
| `system/` | Vorlagen für systemd, ALSA (`dmix`, damit sich Spotify und AirPlay die Soundkarte teilen), go-librespot und shairport-sync |

- Spotify: [go-librespot](https://github.com/devgianlu/go-librespot), API nur auf `127.0.0.1:3678`
- AirPlay: [shairport-sync](https://github.com/mikebrady/shairport-sync) aus den Debian-Paketen
- Bedienfeld: Port 80, Dienst `bauwagen-panel`
