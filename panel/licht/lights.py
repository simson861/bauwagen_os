"""Bauwagen OS – Lampensteuerung über Bluetooth Mesh.

Liest die Netz-Daten (Export aus der App „nRF Mesh“), verbindet sich per
Bluetooth mit einer der Lampen (GATT-Proxy) und schickt darüber Befehle an
alle Lampen. Läuft in einem eigenen Thread mit asyncio, weil die
Bluetooth-Bibliothek bleak asynchron arbeitet.
"""

import asyncio
import colorsys
import json
import os
import random
import threading
import time

from . import mesh

try:
    from bleak import BleakClient, BleakScanner
except ImportError:  # pragma: no cover – auf dem Pi installiert install.sh bleak
    BleakClient = BleakScanner = None

LAMP_MODELS = {"1000", "1300", "1303", "1307"}  # OnOff, Lightness, CTL, HSL
DEFAULT_SRC = 0x7F00          # eigene Absenderadresse des Pi im Mesh
TTL = 7
IDLE_DISCONNECT = 120         # Sekunden ohne Befehl -> Verbindung freigeben
SEQ_RESERVE = 64

COLORS = {
    "rot": "ff0000", "orange": "ff7a00", "gelb": "ffd000", "gruen": "00ff00",
    "grün": "00ff00", "tuerkis": "00ffc8", "türkis": "00ffc8", "blau": "0000ff",
    "lila": "8a00ff", "pink": "ff00a0", "weiss": "ffffff", "weiß": "ffffff",
}


class LightError(Exception):
    pass


def _norm_uuid(u):
    return (u or "").replace("-", "").lower()


def load_mesh_config(path):
    with open(path, encoding="utf-8") as fh:
        cdb = json.load(fh)
    if not cdb.get("netKeys") or not cdb.get("appKeys"):
        raise LightError("In der Datei fehlen Network- oder App-Keys.")
    nk = cdb["netKeys"][0]
    netkey = mesh.NetKey(bytes.fromhex(nk["key"]), nk.get("index", 0))
    ak = next((a for a in cdb["appKeys"] if a.get("boundNetKey", 0) == netkey.index),
              cdb["appKeys"][0])
    appkey = mesh.AppKey(bytes.fromhex(ak["key"]), ak.get("index", 0))

    provisioner_uuids = {_norm_uuid(p.get("UUID")) for p in cdb.get("provisioners", [])}
    used = set()
    lamps = []
    for node in cdb.get("nodes", []):
        addr = int(node.get("unicastAddress", "0"), 16)
        for i, _ in enumerate(node.get("elements", []) or [None]):
            used.add(addr + i)
        if _norm_uuid(node.get("UUID")) in provisioner_uuids or node.get("excluded"):
            continue
        models = {m.get("modelId", "").upper().lstrip("0").rjust(4, "0")
                  for el in node.get("elements", []) for m in el.get("models", [])}
        if not models & LAMP_MODELS:
            continue
        lamps.append({"addr": addr, "name": node.get("name") or "Lampe",
                      "uuid": node.get("UUID")})
    lamps.sort(key=lambda l: l["addr"])
    for n, lamp in enumerate(lamps, 1):
        lamp["nr"] = n

    src = DEFAULT_SRC
    while src in used:
        src -= 1
    iv_index = int(cdb.get("ivIndex", 0) or 0)
    return {"netkey": netkey, "appkey": appkey, "lamps": lamps, "src": src,
            "iv_index": iv_index, "name": cdb.get("meshName", "")}


def hex_to_hsl(color, brightness=1.0):
    color = COLORS.get(color.lower(), color).lstrip("#")
    if len(color) != 6:
        raise LightError("Farbe bitte als Name (rot, blau …) oder Hex wie ff8800 angeben.")
    r, g, b = (int(color[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
    hue, light, sat = colorsys.rgb_to_hls(r, g, b)
    light = max(0.0, min(1.0, light * brightness))
    return round(light * 65535), round(hue * 65535), round(sat * 65535)


class Lights:
    """Thread-sichere Fassade: alle öffentlichen Methoden sind blockierend."""

    def __init__(self, mesh_path, state_path, log=print):
        if BleakClient is None:
            raise LightError("Bluetooth-Bibliothek 'bleak' fehlt (sudo ./install.sh).")
        self.cfg = load_mesh_config(mesh_path)
        self.state_path = state_path
        self.log = log
        self.status = {l["addr"]: {} for l in self.cfg["lamps"]}
        self._state = self._load_state()
        self._client = None
        self._reasm = mesh.ProxyReassembler()
        self._last_used = 0.0
        self._beacon = None
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        self._lock = self._run_sync(self._make_lock())
        asyncio.run_coroutine_threadsafe(self._idle_watch(), self._loop)

    # -- öffentliche, blockierende Methoden --------------------------------
    @property
    def lamps(self):
        return self.cfg["lamps"]

    def resolve(self, target):
        """'alle', Nummer, Adresse oder Teil des Namens -> Liste von Adressen."""
        lamps = self.cfg["lamps"]
        if target in (None, "", "alle", "all"):
            return [l["addr"] for l in lamps]
        t = str(target).strip().lower()
        for l in lamps:
            if t == str(l["nr"]) or t == str(l["addr"]) or t == "0x%04x" % l["addr"]:
                return [l["addr"]]
        hits = [l["addr"] for l in lamps if t in l["name"].lower()]
        if not hits:
            raise LightError("Keine Lampe passt zu '%s'." % target)
        return hits

    def command(self, action, target="alle", value=None, extra=None, timeout=25):
        return self._run_sync(self._command(action, self.resolve(target), value, extra),
                              timeout)

    def refresh(self, target="alle", timeout=25):
        return self._run_sync(self._refresh(self.resolve(target)), timeout)

    def snapshot(self):
        out = []
        for l in self.cfg["lamps"]:
            s = dict(self.status.get(l["addr"], {}))
            s.update(nr=l["nr"], addr=l["addr"], name=l["name"])
            out.append(s)
        return {"lamps": out, "connected": self._client is not None and self._client.is_connected}

    # -- intern ------------------------------------------------------------
    def _run_sync(self, coro, timeout=25):
        fut = asyncio.run_coroutine_threadsafe(coro, self._loop)
        try:
            return fut.result(timeout)
        except asyncio.TimeoutError:
            fut.cancel()
            raise LightError("Zeitüberschreitung bei der Bluetooth-Verbindung.")

    async def _make_lock(self):
        return asyncio.Lock()

    def _load_state(self):
        try:
            with open(self.state_path, encoding="utf-8") as fh:
                st = json.load(fh)
        except (OSError, ValueError):
            st = {}
        st.setdefault("seq", 0)
        st.setdefault("iv_index", self.cfg["iv_index"])
        # Nach einem Neustart sicherheitshalber über die Reserve springen,
        # damit die Lampen keine Nachricht als Wiederholung verwerfen.
        st["seq"] = st.get("reserved", st["seq"])
        st["reserved"] = st["seq"]
        return st

    def _save_state(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self._state, fh)
        os.replace(tmp, self.state_path)

    def _next_seq(self):
        seq = self._state["seq"]
        self._state["seq"] = seq + 1
        if self._state["seq"] >= self._state["reserved"]:
            self._state["reserved"] = self._state["seq"] + SEQ_RESERVE
            self._save_state()
        return seq

    @property
    def _iv(self):
        return self._state["iv_index"]

    async def _find_proxy(self, scan_time=8.0):
        netkey = self.cfg["netkey"]
        addrs = {l["addr"] for l in self.cfg["lamps"]}
        found = await BleakScanner.discover(timeout=scan_time, return_adv=True)
        best = None
        for device, adv in found.values():
            data = None
            for uuid, sd in (adv.service_data or {}).items():
                if uuid.lower() == mesh.PROXY_SERVICE:
                    data = bytes(sd)
            if not data:
                continue
            ours = False
            if data[0] == 0x00 and data[1:9] == netkey.network_id:
                ours = True
            elif data[0] == 0x01 and len(data) >= 17:
                ours = any(netkey.matches_node_identity(data[1:9], data[9:17], a) for a in addrs)
            if ours and (best is None or (adv.rssi or -999) > (best[1].rssi or -999)):
                best = (device, adv)
        return best[0] if best else None

    async def _ensure_connected(self):
        if self._client is not None and self._client.is_connected:
            return
        device = await self._find_proxy()
        if device is None:
            raise LightError("Keine Lampe aus eurem Netz gefunden. Ist nRF Mesh noch "
                             "verbunden (Proxy → Automatic Connection aus)?")
        self.log("Licht: verbinde mit %s" % device.address)
        client = BleakClient(device, disconnected_callback=self._on_disconnect)
        await client.connect(timeout=15)
        self._reasm = mesh.ProxyReassembler()
        self._beacon = asyncio.get_running_loop().create_future()
        await client.start_notify(mesh.PROXY_DATA_OUT, self._on_notify)
        self._client = client
        # Der Proxy schickt nach dem Verbinden einen Beacon mit dem IV-Index.
        try:
            await asyncio.wait_for(asyncio.shield(self._beacon), 2.0)
        except asyncio.TimeoutError:
            pass
        await self._write(mesh.PDU_PROXY_CONFIG, mesh.proxy_set_filter_reject_list(
            self.cfg["netkey"], self._iv, self._next_seq(), self.cfg["src"]))

    def _on_disconnect(self, _client):
        self.log("Licht: Verbindung getrennt")
        self._client = None

    def _on_notify(self, _sender, data):
        try:
            done = self._reasm.feed(bytes(data))
            if not done:
                return
            msg_type, payload = done
            if msg_type == mesh.PDU_BEACON:
                b = mesh.parse_secure_beacon(payload)
                if b and b[0] == self.cfg["netkey"].network_id:
                    if b[1] != self._state["iv_index"]:
                        self.log("Licht: IV-Index %d" % b[1])
                        self._state["iv_index"] = b[1]
                        self._save_state()
                    if self._beacon is not None and not self._beacon.done():
                        self._beacon.set_result(True)
            elif msg_type == mesh.PDU_NETWORK:
                self._handle_network(payload)
        except Exception as err:  # niemals den Bluetooth-Callback abstürzen lassen
            self.log("Licht: Fehler beim Empfang: %s" % err)

    def _handle_network(self, pdu):
        d = mesh.decode_network_pdu(self.cfg["netkey"], self._iv, pdu)
        if not d or d["ctl"] or d["src"] == self.cfg["src"]:
            return
        access = mesh.decode_access(self.cfg["appkey"], d["seq"], d["src"], d["dst"],
                                    d["iv_index"], d["transport"])
        if access is None:
            return
        st = mesh.parse_status(access)
        if st and d["src"] in self.status:
            self.status[d["src"]].update(st, seen=time.time())

    async def _write(self, msg_type, data):
        for seg in mesh.proxy_segments(msg_type, data, max_payload=19):
            await self._client.write_gatt_char(mesh.PROXY_DATA_IN, seg, response=False)

    async def _send(self, dst, access_payload):
        seq = self._next_seq()
        cfg = self.cfg
        lower = mesh.encode_access(cfg["appkey"], seq, cfg["src"], dst, self._iv, access_payload)
        pdu = mesh.encode_network_pdu(cfg["netkey"], self._iv, 0, TTL, seq, cfg["src"], dst, lower)
        await self._write(mesh.PDU_NETWORK, pdu)

    async def _command(self, action, addrs, value, extra):
        extra = extra or {}
        async with self._lock:
            await self._ensure_connected()
            self._last_used = time.time()
            for addr in addrs:
                st = self.status.setdefault(addr, {})
                tid = random.randint(0, 255)
                if action == "an":
                    level = st.get("level") or 65535
                    msg = mesh.msg_lightness_set(level, tid)
                    st.update(on=True, lightness=level)
                elif action == "aus":
                    msg = mesh.msg_onoff_set(False, tid)
                    st.update(on=False)
                elif action == "hell":
                    level = round(max(1, min(100, int(value))) / 100 * 65535)
                    msg = mesh.msg_lightness_set(level, tid)
                    st.update(on=True, lightness=level, level=level)
                elif action == "weiss":
                    temp = max(800, min(20000, int(value)))
                    level = st.get("level") or 65535
                    msg = mesh.msg_ctl_set(level, temp, tid)
                    st.update(on=True, temperature=temp, mode="weiss", lightness=level)
                elif action == "farbe":
                    bright = float(extra.get("brightness", 100)) / 100
                    light, hue, sat = hex_to_hsl(str(value), bright)
                    msg = mesh.msg_hsl_set(light, hue, sat, tid)
                    st.update(on=True, mode="farbe", color=str(value), hue=hue, saturation=sat)
                else:
                    raise LightError("Unbekannter Befehl: %s" % action)
                await self._send(addr, msg)
                await asyncio.sleep(0.12)  # dem Mesh etwas Luft lassen
            await asyncio.sleep(0.6)  # auf Antworten warten
        return self.snapshot()

    async def _refresh(self, addrs):
        async with self._lock:
            await self._ensure_connected()
            self._last_used = time.time()
            for addr in addrs:
                for op in (mesh.OP_ONOFF_GET, mesh.OP_LIGHTNESS_GET):
                    await self._send(addr, mesh.msg_get(op))
                    await asyncio.sleep(0.12)
            await asyncio.sleep(1.5)
        return self.snapshot()

    async def _idle_watch(self):
        while True:
            await asyncio.sleep(10)
            if self._client is not None and self._client.is_connected \
                    and time.time() - self._last_used > IDLE_DISCONNECT \
                    and not self._lock.locked():
                self.log("Licht: Verbindung nach Leerlauf freigegeben")
                try:
                    await self._client.disconnect()
                except Exception:
                    pass
                self._client = None
