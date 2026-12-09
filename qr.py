"""Pure-Python QR code generator for Android Wireless Debugging pairing."""
import base64
import secrets
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QColor, QImage

# Error Correction Level M parameters for QR Versions 1..6:
# (version, total_data_codewords, ec_per_block, block_count, alignment_positions)
_VERSION_SPECS = (
    (1, 16, 10, 1, ()),
    (2, 28, 16, 1, (6, 18)),
    (3, 44, 26, 1, (6, 22)),
    (4, 64, 18, 2, (6, 26)),
    (5, 86, 24, 2, (6, 30)),
    (6, 108, 16, 4, (6, 34)),
)

_MASKS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: (r // 2 + c // 3) % 2 == 0,
    lambda r, c: (r * c) % 2 + (r * c) % 3 == 0,
    lambda r, c: ((r * c) % 2 + (r * c) % 3) % 2 == 0,
    lambda r, c: ((r + c) % 2 + (r * c) % 3) % 2 == 0,
)

# Precompute GF(256) tables with primitive polynomial 0x11D.
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_val = 1
for _i in range(255):
    _GF_EXP[_i] = _val
    _GF_LOG[_val] = _i
    _val <<= 1
    if _val & 0x100:
        _val ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a, b):
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator(degree):
    poly = [1]
    for i in range(degree):
        factor = [1, _GF_EXP[i]]
        nxt = [0] * (len(poly) + 1)
        for j, p in enumerate(poly):
            for k, f in enumerate(factor):
                nxt[j + k] ^= _gf_mul(p, f)
        poly = nxt
    return poly


def _rs_remainder(data, ec_len):
    gen = _rs_generator(ec_len)
    buf = list(data) + [0] * ec_len
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data):]


def _format_bits(mask_id):
    # EC level M = 0b00, followed by 3-bit mask_id.
    data = mask_id & 0x07
    rem = data << 10
    for bit in range(14, 9, -1):
        if rem & (1 << bit):
            rem ^= 0x537 << (bit - 10)
    return ((data << 10) | rem) ^ 0x5412


def _encode_data(raw_bytes, total_data_cw):
    bits = []

    def push(value, length):
        for shift in range(length - 1, -1, -1):
            bits.append((value >> shift) & 1)

    push(0b0100, 4)  # Byte mode
    push(len(raw_bytes), 8)
    for b in raw_bytes:
        push(b, 8)

    cap_bits = total_data_cw * 8
    terminator = min(4, cap_bits - len(bits))
    push(0, terminator)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords = []
    for i in range(0, len(bits), 8):
        byte = 0
        for b in bits[i:i + 8]:
            byte = (byte << 1) | b
        codewords.append(byte)

    pad = (0xEC, 0x11)
    idx = 0
    while len(codewords) < total_data_cw:
        codewords.append(pad[idx & 1])
        idx += 1
    return codewords


def _interleave(codewords, ec_len, blocks):
    block_size = len(codewords) // blocks
    data_blocks = [codewords[i * block_size:(i + 1) * block_size] for i in range(blocks)]
    ec_blocks = [_rs_remainder(blk, ec_len) for blk in data_blocks]

    stream = []
    for col in range(block_size):
        for blk in data_blocks:
            stream.append(blk[col])
    for col in range(ec_len):
        for ec in ec_blocks:
            stream.append(ec[col])
    return stream


def _place_function_patterns(size, alignment_positions):
    grid = [[0] * size for _ in range(size)]
    reserved = [[False] * size for _ in range(size)]

    def set_func(r, c, val):
        if 0 <= r < size and 0 <= c < size:
            grid[r][c] = 1 if val else 0
            reserved[r][c] = True

    def draw_finder(top, left):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                r, c = top + dr, left + dc
                if not (0 <= r < size and 0 <= c < size):
                    continue
                if dr in (-1, 7) or dc in (-1, 7):
                    set_func(r, c, 0)
                elif dr in (0, 6) or dc in (0, 6) or (2 <= dr <= 4 and 2 <= dc <= 4):
                    set_func(r, c, 1)
                else:
                    set_func(r, c, 0)

    draw_finder(0, 0)
    draw_finder(0, size - 7)
    draw_finder(size - 7, 0)

    # Alignment patterns
    for ar in alignment_positions:
        for ac in alignment_positions:
            if reserved[ar][ac]:
                continue
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    val = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0
                    set_func(ar + dr, ac + dc, val)

    # Timing patterns
    for i in range(8, size - 8):
        val = 1 if i % 2 == 0 else 0
        set_func(6, i, val)
        set_func(i, 6, val)

    # Dark module
    set_func(size - 8, 8, 1)

    # Reserve format info cells
    for i in range(9):
        if i != 6:
            reserved[8][i] = True
            reserved[i][8] = True
    for i in range(8):
        reserved[8][size - 1 - i] = True
        reserved[size - 1 - i][8] = True

    return grid, reserved


def _place_data(grid, reserved, stream):
    size = len(grid)
    bit_stream = []
    for byte in stream:
        for shift in range(7, -1, -1):
            bit_stream.append((byte >> shift) & 1)

    bit_idx = 0
    col = size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if not reserved[row][c]:
                    grid[row][c] = bit_stream[bit_idx] if bit_idx < len(bit_stream) else 0
                    bit_idx += 1
        col -= 2
        upward = not upward


def _apply_format_info(grid, mask_id):
    size = len(grid)
    fmt = _format_bits(mask_id)
    coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords_b = [
        (size - 1, 8), (size - 2, 8), (size - 3, 8), (size - 4, 8),
        (size - 5, 8), (size - 6, 8), (size - 7, 8),
        (8, size - 8), (8, size - 7), (8, size - 6), (8, size - 5),
        (8, size - 4), (8, size - 3), (8, size - 2), (8, size - 1),
    ]
    for i in range(15):
        bit = (fmt >> (14 - i)) & 1
        ra, ca = coords_a[i]
        rb, cb = coords_b[i]
        grid[ra][ca] = bit
        grid[rb][cb] = bit


def _penalty(grid):
    size = len(grid)
    score = 0

    # Rule 1: runs of 5+ same color in rows and columns
    for r in range(size):
        run = 1
        for c in range(1, size):
            if grid[r][c] == grid[r][c - 1]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)
    for c in range(size):
        run = 1
        for r in range(1, size):
            if grid[r][c] == grid[r - 1][c]:
                run += 1
            else:
                if run >= 5:
                    score += 3 + (run - 5)
                run = 1
        if run >= 5:
            score += 3 + (run - 5)

    # Rule 2: 2x2 blocks
    for r in range(size - 1):
        for c in range(size - 1):
            v = grid[r][c]
            if v == grid[r][c + 1] == grid[r + 1][c] == grid[r + 1][c + 1]:
                score += 3

    # Rule 3: finder-like 1:1:3:1:1 patterns
    p1 = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    p2 = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]
    for r in range(size):
        row = grid[r]
        for c in range(size - 10):
            seg = row[c:c + 11]
            if seg == p1 or seg == p2:
                score += 40
    for c in range(size):
        col = [grid[r][c] for r in range(size)]
        for r in range(size - 10):
            seg = col[r:r + 11]
            if seg == p1 or seg == p2:
                score += 40

    # Rule 4: dark module ratio
    dark = sum(sum(row) for row in grid)
    percent = (dark * 100) // (size * size)
    prev_mult = abs(percent - (percent % 5) - 50) // 5
    next_mult = abs(percent - (percent % 5) + 5 - 50) // 5
    score += min(prev_mult, next_mult) * 10
    return score


def encode_qr_matrix(text):
    """Encode text into a 2D list of 0/1 modules (QR EC level M, versions 1..6)."""
    raw = text.encode("utf-8")
    spec = None
    for candidate in _VERSION_SPECS:
        # 4-bit mode + 8-bit length + 4-bit terminator = 16 bits = 2 bytes overhead
        if len(raw) + 2 <= candidate[1]:
            spec = candidate
            break
    if spec is None:
        raise ValueError(f"QR payload too long ({len(raw)} bytes).")

    version, total_data_cw, ec_len, blocks, alignment = spec
    size = 17 + 4 * version
    codewords = _encode_data(raw, total_data_cw)
    stream = _interleave(codewords, ec_len, blocks)

    base_grid, reserved = _place_function_patterns(size, alignment)
    _place_data(base_grid, reserved, stream)

    best_grid = None
    best_score = None
    for mask_id, mask_fn in enumerate(_MASKS):
        candidate = [row[:] for row in base_grid]
        for r in range(size):
            for c in range(size):
                if not reserved[r][c] and mask_fn(r, c):
                    candidate[r][c] ^= 1
        _apply_format_info(candidate, mask_id)
        sc = _penalty(candidate)
        if best_score is None or sc < best_score:
            best_score = sc
            best_grid = candidate
    return best_grid


def generate_pairing_credentials():
    """Return a random (service_name, password) pair for ADB TLS QR pairing."""
    return f"scrcpydeck-{secrets.token_hex(4)}", secrets.token_hex(6)


def pairing_payload(service_name, password):
    """Format the Android Wireless Debugging QR code payload."""
    return f"WIFI:T:ADB;S:{service_name};P:{password};;"


def qr_data_uri(text, scale=6, border=4):
    """Render text as a crisp base64 PNG data URI suitable for QML Image."""
    matrix = encode_qr_matrix(text)
    size = len(matrix)
    full = size + 2 * border
    img = QImage(full, full, QImage.Format_RGB32)
    img.fill(QColor(255, 255, 255))
    black = QColor(0, 0, 0).rgb()
    for r, row in enumerate(matrix):
        for c, bit in enumerate(row):
            if bit:
                img.setPixel(c + border, r + border, black)
    if scale > 1:
        img = img.scaled(full * scale, full * scale, Qt.IgnoreAspectRatio, Qt.FastTransformation)
    buf = QBuffer()
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    encoded = base64.b64encode(bytes(buf.data())).decode("ascii")
    return f"data:image/png;base64,{encoded}"
