"""金财代账滑块验证码自检：真实下发的底图/拼图块离线求解。

运行：python3 -m unittest tests.test_jc_captcha -v
"""

import os
import unittest

from fxy_bridge.platforms.jc.captcha import decode_png, solve_block_x

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")


def _read(name: str) -> bytes:
    with open(os.path.join(FIXTURES, name), "rb") as f:
        return f.read()


class CaptchaTest(unittest.TestCase):
    def test_solve_block_x_hits_notch(self):
        """实测登录通过的 slideBlockX=74；带 blockY 与纯全图搜索都必须命中。"""
        canvas = _read("jc_captcha_bg.png")
        block = _read("jc_captcha_block.png")
        self.assertEqual(solve_block_x(canvas, block, 17), 74)
        self.assertEqual(solve_block_x(canvas, block), 74)

    def test_decode_png_shape(self):
        width, height, rows = decode_png(_read("jc_captcha_bg.png"))
        self.assertEqual((width, height), (264, 127))
        self.assertEqual(len(rows), 127)
        self.assertEqual(len(rows[0]), 264 * 4)

    def test_decode_rejects_non_png(self):
        with self.assertRaises(ValueError):
            decode_png(b"not a png")


if __name__ == "__main__":
    unittest.main()
