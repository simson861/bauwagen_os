"""Bluetooth Mesh – nur das, was wir brauchen, um Lampen über einen
GATT-Proxy zu steuern (Mesh Profile 1.0.1, Kapitel 3 und 6).

Reine Rechenfunktionen ohne Bluetooth-Zugriff, damit sie sich mit den
Beispieldaten aus der Spezifikation prüfen lassen (siehe test_mesh.py).
"""

import struct

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.ciphers.aead import AESCCM
from cryptography.hazmat.primitives.cmac import CMAC

# GATT-UUIDs des Mesh-Proxy-Dienstes
PROXY_SERVICE = "00001828-0000-1000-8000-00805f9b34fb"
PROXY_DATA_IN = "00002add-0000-1000-8000-00805f9b34fb"
PROXY_DATA_OUT = "00002ade-0000-1000-8000-00805f9b34fb"

# Proxy-PDU-Typen
PDU_NETWORK = 0x00
PDU_BEACON = 0x01
PDU_PROXY_CONFIG = 0x02


# ---------------------------------------------------------------------------
# Krypto-Grundfunktionen (Kapitel 3.8.2)
# ---------------------------------------------------------------------------

def aes_cmac(key, msg):
    c = CMAC(algorithms.AES(key))
    c.update(msg)
    return c.finalize()


def aes_ecb(key, block):
    enc = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    return enc.update(block) + enc.finalize()


def s1(m):
    return aes_cmac(b"\x00" * 16, m)


def k1(n, salt, p):
    return aes_cmac(aes_cmac(salt, n), p)


def k2(n, p=b"\x00"):
    t = aes_cmac(s1(b"smk2"), n)
    t1 = aes_cmac(t, p + b"\x01")
    t2 = aes_cmac(t, t1 + p + b"\x02")
    t3 = aes_cmac(t, t2 + p + b"\x03")
    return t1[15] & 0x7F, t2, t3


def k3(n):
    t = aes_cmac(s1(b"smk3"), n)
    return aes_cmac(t, b"id64\x01")[8:]


def k4(n):
    t = aes_cmac(s1(b"smk4"), n)
    return aes_cmac(t, b"id6\x01")[15] & 0x3F


# ---------------------------------------------------------------------------
# Schlüssel
# ---------------------------------------------------------------------------

class NetKey:
    def __init__(self, key, index=0):
        self.key = bytes(key)
        self.index = index
        self.nid, self.encryption_key, self.privacy_key = k2(self.key)
        self.network_id = k3(self.key)
        self.identity_key = k1(self.key, s1(b"nkik"), b"id128\x01")

    def matches_node_identity(self, hash8, random8, address):
        data = b"\x00" * 6 + random8 + address.to_bytes(2, "big")
        return aes_ecb(self.identity_key, data)[8:] == hash8


class AppKey:
    def __init__(self, key, index=0):
        self.key = bytes(key)
        self.index = index
        self.aid = k4(self.key)


# ---------------------------------------------------------------------------
# Nonces (Kapitel 3.8.5)
# ---------------------------------------------------------------------------

def _b(value, length):
    return value.to_bytes(length, "big")


def network_nonce(ctl_ttl, seq, src, iv_index):
    return bytes([0x00, ctl_ttl]) + _b(seq, 3) + _b(src, 2) + b"\x00\x00" + _b(iv_index, 4)


def proxy_nonce(seq, src, iv_index):
    return bytes([0x03, 0x00]) + _b(seq, 3) + _b(src, 2) + b"\x00\x00" + _b(iv_index, 4)


def access_nonce(seq, src, dst, iv_index, device_key=False):
    return bytes([0x02 if device_key else 0x01, 0x00]) + _b(seq, 3) + _b(src, 2) \
        + _b(dst, 2) + _b(iv_index, 4)


# ---------------------------------------------------------------------------
# Transport- und Netzwerkschicht
# ---------------------------------------------------------------------------

MAX_UNSEGMENTED_ACCESS = 11


def encode_access(key, seq, src, dst, iv_index, access_payload, device_key=False):
    """Unsegmentierte Lower-Transport-PDU mit verschlüsselter Nachricht."""
    if len(access_payload) > MAX_UNSEGMENTED_ACCESS:
        raise ValueError("Nachricht zu lang für eine unsegmentierte PDU")
    nonce = access_nonce(seq, src, dst, iv_index, device_key)
    upper = AESCCM(key.key if hasattr(key, "key") else key, tag_length=4) \
        .encrypt(nonce, access_payload, None)
    header = 0x00 if device_key else (0x40 | key.aid)  # SEG=0, AKF, AID
    return bytes([header]) + upper


def decode_access(appkey, seq, src, dst, iv_index, lower):
    """Entschlüsselt eine unsegmentierte Access-PDU. None, wenn nicht für uns."""
    if not lower or lower[0] & 0x80:          # segmentiert -> ignorieren
        return None
    if not lower[0] & 0x40 or (lower[0] & 0x3F) != appkey.aid:
        return None
    try:
        return AESCCM(appkey.key, tag_length=4).decrypt(
            access_nonce(seq, src, dst, iv_index), lower[1:], None)
    except InvalidTag:
        return None


def encode_network_pdu(netkey, iv_index, ctl, ttl, seq, src, dst, transport,
                       proxy_config=False):
    ctl_ttl = (ctl << 7) | (ttl & 0x7F)
    mic_len = 8 if ctl else 4
    nonce = proxy_nonce(seq, src, iv_index) if proxy_config \
        else network_nonce(ctl_ttl, seq, src, iv_index)
    enc = AESCCM(netkey.encryption_key, tag_length=mic_len).encrypt(
        nonce, _b(dst, 2) + transport, None)
    pecb = aes_ecb(netkey.privacy_key, b"\x00" * 5 + _b(iv_index, 4) + enc[:7])
    header = bytes([ctl_ttl]) + _b(seq, 3) + _b(src, 2)
    obfuscated = bytes(a ^ b for a, b in zip(header, pecb[:6]))
    return bytes([((iv_index & 1) << 7) | netkey.nid]) + obfuscated + enc


def decode_network_pdu(netkey, iv_index, pdu, proxy_config=False):
    """Gibt dict(ctl, ttl, seq, src, dst, transport, iv_index) zurück oder None."""
    if len(pdu) < 14 or (pdu[0] & 0x7F) != netkey.nid:
        return None
    if (pdu[0] >> 7) != (iv_index & 1):
        iv_index -= 1
    pecb = aes_ecb(netkey.privacy_key, b"\x00" * 5 + _b(iv_index, 4) + pdu[7:14])
    header = bytes(a ^ b for a, b in zip(pdu[1:7], pecb[:6]))
    ctl_ttl = header[0]
    ctl = ctl_ttl >> 7
    seq = int.from_bytes(header[1:4], "big")
    src = int.from_bytes(header[4:6], "big")
    nonce = proxy_nonce(seq, src, iv_index) if proxy_config \
        else network_nonce(ctl_ttl, seq, src, iv_index)
    try:
        plain = AESCCM(netkey.encryption_key, tag_length=8 if ctl else 4).decrypt(
            nonce, pdu[7:], None)
    except InvalidTag:
        return None
    return {"ctl": ctl, "ttl": ctl_ttl & 0x7F, "seq": seq, "src": src,
            "dst": int.from_bytes(plain[:2], "big"), "transport": plain[2:],
            "iv_index": iv_index}


# ---------------------------------------------------------------------------
# Proxy-Protokoll (Kapitel 6)
# ---------------------------------------------------------------------------

def proxy_segments(msg_type, data, max_payload=19):
    """Teilt eine Proxy-PDU in Stücke, die in eine GATT-Schreiboperation passen."""
    if len(data) <= max_payload:
        return [bytes([msg_type]) + data]
    chunks = [data[i:i + max_payload] for i in range(0, len(data), max_payload)]
    out = []
    for i, chunk in enumerate(chunks):
        sar = 0b01 if i == 0 else (0b11 if i == len(chunks) - 1 else 0b10)
        out.append(bytes([(sar << 6) | msg_type]) + chunk)
    return out


class ProxyReassembler:
    def __init__(self):
        self._buf = None
        self._type = None

    def feed(self, packet):
        """Gibt (typ, daten) zurück, sobald eine PDU komplett ist."""
        if not packet:
            return None
        sar, msg_type, data = packet[0] >> 6, packet[0] & 0x3F, bytes(packet[1:])
        if sar == 0b00:
            self._buf = None
            return msg_type, data
        if sar == 0b01:
            self._buf, self._type = bytearray(data), msg_type
            return None
        if self._buf is None or msg_type != self._type:
            self._buf = None
            return None
        self._buf += data
        if sar == 0b11:
            done, self._buf = bytes(self._buf), None
            return msg_type, done
        return None


def proxy_set_filter_reject_list(netkey, iv_index, seq, src):
    """Proxy-Konfiguration: 'Filter = leere Sperrliste', also alles weiterleiten.
    Ohne das schickt der Proxy uns keine Antworten der Lampen."""
    return encode_network_pdu(netkey, iv_index, ctl=1, ttl=0, seq=seq, src=src,
                              dst=0x0000, transport=b"\x00\x01", proxy_config=True)


def parse_secure_beacon(data):
    """Secure Network Beacon -> (network_id, iv_index, iv_update) oder None."""
    if len(data) < 22 or data[0] != 0x01:
        return None
    flags = data[1]
    return data[2:10], int.from_bytes(data[10:14], "big"), bool(flags & 0x02)


# ---------------------------------------------------------------------------
# Licht-Nachrichten (Mesh Model 1.0.1)
# ---------------------------------------------------------------------------

OP_ONOFF_GET, OP_ONOFF_SET, OP_ONOFF_SET_UNACK, OP_ONOFF_STATUS = 0x8201, 0x8202, 0x8203, 0x8204
OP_LIGHTNESS_GET, OP_LIGHTNESS_SET, OP_LIGHTNESS_STATUS = 0x824B, 0x824C, 0x824E
OP_CTL_GET, OP_CTL_SET, OP_CTL_STATUS = 0x825D, 0x825E, 0x8260
OP_HSL_GET, OP_HSL_SET, OP_HSL_STATUS = 0x826D, 0x8276, 0x8278


def _op(opcode):
    return opcode.to_bytes(2, "big")


def msg_onoff_set(on, tid):
    return _op(OP_ONOFF_SET) + bytes([1 if on else 0, tid & 0xFF])


def msg_lightness_set(lightness, tid):
    return _op(OP_LIGHTNESS_SET) + struct.pack("<HB", lightness, tid & 0xFF)


def msg_ctl_set(lightness, temperature, tid):
    return _op(OP_CTL_SET) + struct.pack("<HHhB", lightness, temperature, 0, tid & 0xFF)


def msg_hsl_set(lightness, hue, saturation, tid):
    return _op(OP_HSL_SET) + struct.pack("<HHHB", lightness, hue, saturation, tid & 0xFF)


def msg_get(opcode):
    return _op(opcode)


def split_opcode(payload):
    if not payload:
        return None, b""
    b0 = payload[0]
    if b0 & 0x80 == 0:
        return b0, payload[1:]
    if b0 & 0xC0 == 0x80:
        return int.from_bytes(payload[:2], "big"), payload[2:]
    return int.from_bytes(payload[:3], "big"), payload[3:]


def parse_status(payload):
    """Statusmeldung einer Lampe -> dict mit den bekannten Werten."""
    opcode, p = split_opcode(payload)
    try:
        if opcode == OP_ONOFF_STATUS and len(p) >= 1:
            return {"on": bool(p[0])}
        if opcode == OP_LIGHTNESS_STATUS and len(p) >= 2:
            (lightness,) = struct.unpack_from("<H", p)
            return {"lightness": lightness}
        if opcode == OP_CTL_STATUS and len(p) >= 4:
            lightness, temperature = struct.unpack_from("<HH", p)
            return {"lightness": lightness, "temperature": temperature, "mode": "weiss"}
        if opcode == OP_HSL_STATUS and len(p) >= 6:
            lightness, hue, saturation = struct.unpack_from("<HHH", p)
            return {"lightness": lightness, "hue": hue, "saturation": saturation}
    except struct.error:
        return None
    return None
