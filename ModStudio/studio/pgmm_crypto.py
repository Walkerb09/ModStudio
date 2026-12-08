"""Pixel Game Maker MV file encryption (decrypt + re-encrypt), self-contained.

Format (from the MIT-licensed decoders blluv/pgmm_decrypt and nosini/PGMMV-decrypt):
- data/info.json "key": base64, decoded with the keyless "weak" cipher in CBC mode with the fixed IV below; the game
  key ends at the first NUL byte. A key of 8 bytes or less (or none) means the weak cipher is used for files too;
  otherwise Twofish (128/192/256 by key length, zero-padded).
- An encrypted file is b"enc" + 1 byte padding count + 16-byte CBC blocks (fixed IV). Files without the header are
  plain and pass through unchanged.
- Each file's Twofish key is the game key with the little-endian bytes of the plain length (high zero bytes
  dropped) XORed into its first bytes, and zero bytes of that XORed part replaced by 0x01.

Twofish is implemented here (checked against the published test vectors); decryption is vectorised with numpy so
whole games decrypt quickly; encryption (CBC) is sequential and only used for the files a mod changed.
"""
import base64
import json

IV = bytes.fromhex("A047E93D230A4C62A744B1A4EE857FBA")
HEADER = b"enc"

# --- Twofish ---------------------------------------------------------------------------------------------------------
_T = {
    0: ([0x8, 0x1, 0x7, 0xD, 0x6, 0xF, 0x3, 0x2, 0x0, 0xB, 0x5, 0x9, 0xE, 0xC, 0xA, 0x4],
        [0xE, 0xC, 0xB, 0x8, 0x1, 0x2, 0x3, 0x5, 0xF, 0x4, 0xA, 0x6, 0x7, 0x0, 0x9, 0xD],
        [0xB, 0xA, 0x5, 0xE, 0x6, 0xD, 0x9, 0x0, 0xC, 0x8, 0xF, 0x3, 0x2, 0x4, 0x7, 0x1],
        [0xD, 0x7, 0xF, 0x4, 0x1, 0x2, 0x6, 0xE, 0x9, 0xB, 0x3, 0x0, 0x8, 0x5, 0xC, 0xA]),
    1: ([0x2, 0x8, 0xB, 0xD, 0xF, 0x7, 0x6, 0xE, 0x3, 0x1, 0x9, 0x4, 0x0, 0xA, 0xC, 0x5],
        [0x1, 0xE, 0x2, 0xB, 0x4, 0xC, 0x3, 0x7, 0x6, 0xD, 0xA, 0x5, 0xF, 0x9, 0x0, 0x8],
        [0x4, 0xC, 0x7, 0x5, 0x1, 0x6, 0x9, 0xA, 0x0, 0xE, 0xD, 0x8, 0x2, 0xB, 0x3, 0xF],
        [0xB, 0x9, 0x5, 0x1, 0xC, 0x3, 0xD, 0xE, 0x6, 0x4, 0x7, 0xF, 0x2, 0x0, 0x8, 0xA]),
}


def _ror4(x, n):
    return ((x >> n) | (x << (4 - n))) & 0xF


def _qperm(t, x):
    a0, b0 = x >> 4, x & 0xF
    a1, b1 = a0 ^ b0, a0 ^ _ror4(b0, 1) ^ ((8 * a0) & 0xF)
    a2, b2 = t[0][a1], t[1][b1]
    a3, b3 = a2 ^ b2, a2 ^ _ror4(b2, 1) ^ ((8 * a2) & 0xF)
    a4, b4 = t[2][a3], t[3][b3]
    return (b4 << 4) | a4


Q0 = [_qperm(_T[0], x) for x in range(256)]
Q1 = [_qperm(_T[1], x) for x in range(256)]


def _gf_mul(a, b, poly):
    r = 0
    while b:
        if b & 1:
            r ^= a
        a <<= 1
        if a & 0x100:
            a ^= poly
        b >>= 1
    return r


MDS = [[0x01, 0xEF, 0x5B, 0x5B], [0x5B, 0xEF, 0xEF, 0x01], [0xEF, 0x5B, 0x01, 0xEF], [0xEF, 0x01, 0xEF, 0x5B]]
RS = [[0x01, 0xA4, 0x55, 0x87, 0x5A, 0x58, 0xDB, 0x9E], [0xA4, 0x56, 0x82, 0xF3, 0x1E, 0xC6, 0x68, 0xE5],
      [0x02, 0xA1, 0xFC, 0xC1, 0x47, 0xAE, 0x3D, 0x19], [0xA4, 0x55, 0x87, 0x5A, 0x58, 0xDB, 0x9E, 0x03]]
_MDS_COL = [[[_gf_mul(MDS[r][c], v, 0x169) for r in range(4)] for v in range(256)] for c in range(4)]


def _mds_col(c, v):
    b = _MDS_COL[c][v]
    return b[0] | (b[1] << 8) | (b[2] << 16) | (b[3] << 24)


def _rol(x, n):
    return ((x << n) | (x >> (32 - n))) & 0xFFFFFFFF


def _ror(x, n):
    return ((x >> n) | (x << (32 - n))) & 0xFFFFFFFF


# the q-chains of h(), per byte position, outermost (applied last) first
_CHAIN = {0: (Q1, Q0, Q0, Q1, Q1), 1: (Q0, Q0, Q1, Q1, Q0), 2: (Q1, Q1, Q0, Q0, Q0), 3: (Q0, Q1, Q1, Q0, Q1)}


def _sbox(i, x, L):
    """Byte i of h() before the MDS: x through the q permutations, XORed with the key words L (L[0] innermost last)."""
    k = len(L)
    c = _CHAIN[i]
    if k == 4:
        x = c[4][x] ^ ((L[3] >> (8 * i)) & 0xFF)
    if k >= 3:
        x = c[3][x] ^ ((L[2] >> (8 * i)) & 0xFF)
    x = c[2][x] ^ ((L[1] >> (8 * i)) & 0xFF)
    x = c[1][x] ^ ((L[0] >> (8 * i)) & 0xFF)
    return c[0][x]


def _h(X, L):
    out = 0
    for i in range(4):
        out ^= _mds_col(i, _sbox(i, (X >> (8 * i)) & 0xFF, L))
    return out


class Twofish:
    def __init__(self, key: bytes):
        n = 16 if len(key) <= 16 else 24 if len(key) <= 24 else 32
        key = key.ljust(n, b"\0")[:n]
        k = n // 8
        words = [int.from_bytes(key[4 * i:4 * i + 4], "little") for i in range(2 * k)]
        me, mo = words[0::2], words[1::2]
        s = []
        for i in range(k):
            m = key[8 * i:8 * i + 8]
            v = 0
            for r in range(4):
                b = 0
                for c in range(8):
                    b ^= _gf_mul(RS[r][c], m[c], 0x14D)
                v |= b << (8 * r)
            s.append(v)
        s = s[::-1]                                       # S = (S_k-1, ..., S_0)
        self.K = []
        rho = 0x01010101
        for i in range(20):
            a = _h((2 * i * rho) & 0xFFFFFFFF, me)
            b = _rol(_h(((2 * i + 1) * rho) & 0xFFFFFFFF, mo), 8)
            self.K.append((a + b) & 0xFFFFFFFF)
            self.K.append(_rol((a + 2 * b) & 0xFFFFFFFF, 9))
        self.S = [[_mds_col(i, _sbox(i, x, s)) for x in range(256)] for i in range(4)]

    def _g(self, x):
        S = self.S
        return S[0][x & 0xFF] ^ S[1][(x >> 8) & 0xFF] ^ S[2][(x >> 16) & 0xFF] ^ S[3][x >> 24]

    def encrypt_block(self, block: bytes) -> bytes:
        K, g = self.K, self._g
        r = [int.from_bytes(block[4 * j:4 * j + 4], "little") ^ K[j] for j in range(4)]
        r0, r1, r2, r3 = r
        for rnd in range(16):
            t0 = g(r0)
            t1 = g(_rol(r1, 8))
            f0 = (t0 + t1 + K[2 * rnd + 8]) & 0xFFFFFFFF
            f1 = (t0 + 2 * t1 + K[2 * rnd + 9]) & 0xFFFFFFFF
            r2 = _ror(r2 ^ f0, 1)
            r3 = _rol(r3, 1) ^ f1
            r0, r1, r2, r3 = r2, r3, r0, r1
        out = [r2 ^ K[4], r3 ^ K[5], r0 ^ K[6], r1 ^ K[7]]
        return b"".join(w.to_bytes(4, "little") for w in out)

    def decrypt_block(self, block: bytes) -> bytes:
        K, g = self.K, self._g
        c = [int.from_bytes(block[4 * j:4 * j + 4], "little") for j in range(4)]
        r2, r3, r0, r1 = c[0] ^ K[4], c[1] ^ K[5], c[2] ^ K[6], c[3] ^ K[7]
        for rnd in range(15, -1, -1):
            r0, r1, r2, r3 = r2, r3, r0, r1
            t0 = g(r0)
            t1 = g(_rol(r1, 8))
            f0 = (t0 + t1 + K[2 * rnd + 8]) & 0xFFFFFFFF
            f1 = (t0 + 2 * t1 + K[2 * rnd + 9]) & 0xFFFFFFFF
            r2 = _rol(r2, 1) ^ f0
            r3 = _ror(r3 ^ f1, 1)
        out = [r0 ^ K[0], r1 ^ K[1], r2 ^ K[2], r3 ^ K[3]]
        return b"".join(w.to_bytes(4, "little") for w in out)

    def decrypt_blocks_np(self, data: bytes) -> bytes:
        """ECB-decrypt many blocks at once (numpy). CBC decryption is parallel: XOR with the previous ciphertext
        afterwards."""
        import numpy as np
        w = np.frombuffer(data, dtype="<u4").reshape(-1, 4).astype(np.uint32)
        S = [np.array(t, dtype=np.uint32) for t in self.S]
        K = [np.uint32(k) for k in self.K]

        def g(x):
            return S[0][x & 0xFF] ^ S[1][(x >> 8) & 0xFF] ^ S[2][(x >> 16) & 0xFF] ^ S[3][x >> 24]

        def rol(x, n):
            return (x << np.uint32(n)) | (x >> np.uint32(32 - n))

        def ror(x, n):
            return (x >> np.uint32(n)) | (x << np.uint32(32 - n))
        with np.errstate(over="ignore"):
            r2, r3, r0, r1 = w[:, 0] ^ K[4], w[:, 1] ^ K[5], w[:, 2] ^ K[6], w[:, 3] ^ K[7]
            for rnd in range(15, -1, -1):
                r0, r1, r2, r3 = r2, r3, r0, r1
                t0 = g(r0)
                t1 = g(rol(r1, 8))
                f0 = t0 + t1 + K[2 * rnd + 8]
                f1 = t0 + np.uint32(2) * t1 + K[2 * rnd + 9]
                r2 = rol(r2, 1) ^ f0
                r3 = ror(r3 ^ f1, 1)
            out = np.stack([r0 ^ K[0], r1 ^ K[1], r2 ^ K[2], r3 ^ K[3]], axis=1).astype("<u4")
        return out.tobytes()


# --- the keyless "weak" cipher ---------------------------------------------------------------------------------------
class Weak:
    @staticmethod
    def encrypt_block(b):
        w = [b[0:4], b[4:8], b[8:12], b[12:16]]
        w = [w[0][1:] + w[0][:1], w[1][-1:] + w[1][:-1], w[2][1:] + w[2][:1], w[3][-1:] + w[3][:-1]]
        blk = b"".join(w)
        return blk[8:] + blk[:8]

    @staticmethod
    def decrypt_block(b):
        w = [b[0:4], b[4:8], b[8:12], b[12:16]]
        w = [w[0][-1:] + w[0][:-1], w[1][1:] + w[1][:1], w[2][-1:] + w[2][:-1], w[3][1:] + w[3][:1]]
        blk = b"".join(w)
        return blk[-8:] + blk[:-8]


def _xor(a, b):
    return bytes(x ^ y for x, y in zip(a, b))


def cbc_decrypt(cipher, data: bytes) -> bytes:
    if len(data) % 16:
        raise ValueError("encrypted data isn't a whole number of 16-byte blocks")
    if isinstance(cipher, Twofish) and len(data) >= 4096:
        try:
            import numpy as np
            out, step = [], 1 << 23                      # 8 MB at a time keeps memory flat for big files
            for i in range(0, len(data), step):
                chunk = data[i:i + step]
                pt = np.frombuffer(cipher.decrypt_blocks_np(chunk), dtype=np.uint8)
                prev = np.frombuffer((IV if i == 0 else data[i - 16:i]) + chunk[:-16], dtype=np.uint8)
                out.append((pt ^ prev).tobytes())
            return b"".join(out)
        except ImportError:
            pass
    out, prev = bytearray(), IV
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        out += _xor(cipher.decrypt_block(blk), prev)
        prev = blk
    return bytes(out)


def cbc_encrypt(cipher, data: bytes) -> bytes:
    out, prev = bytearray(), IV
    for i in range(0, len(data), 16):
        prev = cipher.encrypt_block(_xor(data[i:i + 16], prev))
        out += prev
    return bytes(out)


# --- PGMMV ---------------------------------------------------------------------------------------------------------
def decode_key(info_json_text):
    """info.json text -> the game key (bytes, NUL-terminated part) or None when the game has no key."""
    try:
        info = json.loads(info_json_text)
    except ValueError:
        return None
    k = info.get("key") if isinstance(info, dict) else None
    if not k:
        return None
    raw = base64.b64decode(k)
    raw = raw[:len(raw) - len(raw) % 16]
    key = cbc_decrypt(Weak, raw)
    return key.split(b"\0", 1)[0]


def encode_key(key: bytes, width=16):
    """The inverse (tests, and a new key for a re-encrypted build)."""
    raw = key.ljust(width, b"\0")
    return base64.b64encode(cbc_encrypt(Weak, raw)).decode()


def file_key(key: bytes, plain_len: int) -> bytes:
    n = 16 if len(key) <= 16 else 24 if len(key) <= 24 else 32
    k = bytearray(key.ljust(n, b"\0"))
    lb = plain_len.to_bytes(8, "little").rstrip(b"\0")
    for i, b in enumerate(lb[:n]):
        x = k[i] ^ b
        k[i] = x or 1
    return bytes(k)


def _cipher(key, plain_len):
    if not key or len(key) <= 8:
        return Weak
    return Twofish(file_key(key, plain_len))


def is_encrypted(data: bytes) -> bool:
    return data[:3] == HEADER and len(data) >= 4 and data[3] < 16 and (len(data) - 4) % 16 == 0


def decrypt(data: bytes, key) -> bytes:
    if not is_encrypted(data):
        return data
    n = len(data) - 4 - data[3]
    return cbc_decrypt(_cipher(key, n), data[4:])[:n]


def encrypt(data: bytes, key) -> bytes:
    pad = (-len(data)) % 16
    return HEADER + bytes([pad]) + cbc_encrypt(_cipher(key, len(data)), data + b"\0" * pad)


def selftest():
    """Known-answer tests (Twofish test vectors) + round trips. -> list of failures."""
    bad = []
    vec = {16: "9F589F5CF6122C32B6BFEC2F2AE8C35A", 24: "EFA71F788965BD4453F860178FC19101",
           32: "57FF739D4DC92C1BD7FC01700CC8216F"}
    for n, ct in vec.items():
        tf = Twofish(b"\0" * n)
        if tf.encrypt_block(b"\0" * 16).hex().upper() != ct:
            bad.append(f"twofish-{n * 8} known answer")
        if tf.decrypt_block(bytes.fromhex(ct)) != b"\0" * 16:
            bad.append(f"twofish-{n * 8} decrypt")
    for key in (None, b"abc", b"0123456789", b"0123456789abcdefXYZ", b"K" * 30):
        for msg in (b"", b"x", b'{"a":1}' * 700, bytes(range(256)) * 40):
            if decrypt(encrypt(msg, key), key) != msg:
                bad.append(f"round trip key={key!r} len={len(msg)}")
    k = b"secretkey123"
    if decode_key(json.dumps({"key": encode_key(k)})) != k or decode_key(json.dumps({"key": encode_key(k, 32)})) != k:
        bad.append("info.json key round trip")
    return bad
