"""金财代账登录滑块验证码：纯 Python 解 PNG + 缺口定位。

金财密码登录强制滑块拼图（POST /v1/edf/slideCaptcha/get 下发底图与拼图块），
登录时把拼图块应放的 left 像素位置作为 slideBlockX 一起提交。这里不复刻前端渲染，
而是用「拼图块轮廓 ≈ 底图缺口轮廓」的梯度匹配定位缺口（实测两套样例都精确命中）：

    对每个候选偏移 (x, y)，取拼图块 mask 边界像素，累加底图梯度幅值均值，最大者即缺口。

只依赖标准库（zlib 解 PNG）。仅当登录时调用一次，几十万次加法，耗时百毫秒级。
"""

from __future__ import annotations

import struct
import zlib

_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}


def _paeth(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    return b if pb <= pc else c


def decode_png(data: bytes) -> tuple[int, int, list[bytearray]]:
    """解 8bit PNG -> (宽, 高, 每行 RGBA 字节)；不支持隔行/调色板（金财下发的是 RGB/RGBA）。"""
    if not data.startswith(_SIGNATURE):
        raise ValueError("不是 PNG 数据")
    pos, idat, width, height, color_type = len(_SIGNATURE), [], 0, 0, 6
    while pos + 8 <= len(data):
        length, ctype = struct.unpack(">I4s", data[pos:pos + 8])
        chunk = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, depth, color_type, _comp, _filt, interlace = struct.unpack(">IIBBBBB", chunk)
            if depth != 8 or interlace != 0 or color_type not in (0, 2, 4, 6):
                raise ValueError(f"不支持的 PNG 格式：depth={depth} color={color_type} interlace={interlace}")
        elif ctype == b"IDAT":
            idat.append(chunk)
        elif ctype == b"IEND":
            break
    raw = zlib.decompress(b"".join(idat))
    bpp = _CHANNELS[color_type]
    stride = width * bpp
    rows: list[bytearray] = []
    prev = bytearray(stride)
    offset = 0
    for _ in range(height):
        filt = raw[offset]
        line = bytearray(raw[offset + 1:offset + 1 + stride])
        offset += 1 + stride
        if filt == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 0xFF
        elif filt == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                left = line[i - bpp] if i >= bpp else 0
                upleft = prev[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + _paeth(left, prev[i], upleft)) & 0xFF
        elif filt != 0:
            raise ValueError(f"不支持的 PNG 行过滤器：{filt}")
        rows.append(line)
        prev = line
    if color_type == 6:
        return width, height, rows
    # 非 RGBA 统一转 RGBA
    rgba: list[bytearray] = []
    for line in rows:
        out = bytearray(width * 4)
        for x in range(width):
            if color_type == 2:
                out[4 * x:4 * x + 3] = line[3 * x:3 * x + 3]
                out[4 * x + 3] = 255
            elif color_type == 0:
                v = line[x]
                out[4 * x:4 * x + 4] = bytes((v, v, v, 255))
            else:  # 4: 灰度 + alpha
                v = line[2 * x]
                out[4 * x:4 * x + 4] = bytes((v, v, v, line[2 * x + 1]))
        rgba.append(out)
    return width, height, rgba


def _gray(rows: list[bytearray], width: int, height: int) -> list[list[int]]:
    out = []
    for y in range(height):
        line = rows[y]
        out.append([(line[4 * x] + line[4 * x + 1] + line[4 * x + 2]) // 3 for x in range(width)])
    return out


def _boundary(mask: list[list[bool]], width: int, height: int) -> list[tuple[int, int]]:
    """拼图块轮廓外侧像素：缺口描边落在 mask 外沿，取外侧匹配才与 slideBlockX 对齐。"""
    points = []
    for y in range(height):
        for x in range(width):
            if mask[y][x]:
                continue
            if ((x > 0 and mask[y][x - 1]) or (x < width - 1 and mask[y][x + 1])
                    or (y > 0 and mask[y - 1][x]) or (y < height - 1 and mask[y + 1][x])):
                points.append((x, y))
    return points


def solve_block_x(canvas_png: bytes, block_png: bytes, block_y: int | None = None) -> int:
    """定位拼图块在底图上的 left 像素（即登录接口的 slideBlockX）。"""
    cw, ch, canvas_rows = decode_png(canvas_png)
    bw, bh, block_rows = decode_png(block_png)
    if bw > cw or bh > ch:
        raise ValueError("拼图块尺寸异常")
    gray = _gray(canvas_rows, cw, ch)
    mask = [[block_rows[y][4 * x + 3] > 0 for x in range(bw)] for y in range(bh)]
    points = _boundary(mask, bw, bh)
    if not points:
        raise ValueError("拼图块为空")
    # 缺口轮廓的梯度：|dx|+|dy|，裁顶避免暗色区域噪声放大
    grad = [[0] * cw for _ in range(ch)]
    for y in range(ch):
        row, up, down = gray[y], gray[max(0, y - 1)], gray[min(ch - 1, y + 1)]
        for x in range(cw):
            left, right = row[max(0, x - 1)], row[min(cw - 1, x + 1)]
            grad[y][x] = min(255, abs(right - left) + abs(down[y] - up[y]))
    ys = [block_y] if block_y is not None else range(0, ch - bh + 1)
    best_score, best_x = -1.0, 0
    for oy in ys:
        oy = max(0, min(ch - bh, int(oy)))
        for ox in range(0, cw - bw + 1):
            total = 0
            for px, py in points:
                total += grad[oy + py][ox + px]
            score = total / len(points)
            if score > best_score:
                best_score, best_x = score, ox
    return best_x
