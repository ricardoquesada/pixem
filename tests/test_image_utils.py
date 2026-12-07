import os
import sys
import tempfile
import unittest

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtGui import QColor, QImage

import image_utils
from image_utils import (
    _ascii_to_petscii_screencode,
    base64_string_to_qimage,
    contrast_text_color,
    qimage_to_base64_string,
    rotated_rectangle_dimensions,
    text_to_qimage,
)


class TestImageUtils(unittest.TestCase):
    def test_base64_roundtrip(self):
        # Create a simple image
        image = QImage(10, 10, QImage.Format_ARGB32)
        image.fill(QColor("red"))

        # Encode
        b64_str = qimage_to_base64_string(image, "PNG")
        self.assertIsNotNone(b64_str)
        self.assertGreater(len(b64_str), 0)

        # Decode
        decoded_image = base64_string_to_qimage(b64_str)
        self.assertFalse(decoded_image.isNull())
        self.assertEqual(decoded_image.width(), 10)
        self.assertEqual(decoded_image.height(), 10)
        self.assertEqual(decoded_image.pixelColor(0, 0), QColor("red"))

    def test_base64_none_input(self):
        self.assertIsNone(qimage_to_base64_string(None))

    def test_base64_invalid_string(self):
        # Invalid base64 string
        img = base64_string_to_qimage("NotValidBase64!!")
        # Should return null image (isNull() == True)
        self.assertTrue(img.isNull())

    def test_ascii_to_petscii(self):
        # Test valid conversions
        # 'A' (65) -> PETSCII 193 -> Screen Code 65
        self.assertEqual(_ascii_to_petscii_screencode("A"), 65)
        # 'a' (97) -> PETSCII 65 -> Screen Code 1
        self.assertEqual(_ascii_to_petscii_screencode("a"), 1)

        # '@' (64) -> PETSCII 64 (0x40).
        # Logic: if <= 63: change nothing? Wait.
        # table[64] = 0xC0 (192).
        # 192 is <= 223? No. <= 254? Yes.
        # Logic: if <= 223: petscii -= 128.
        # 192 - 128 = 64.
        self.assertEqual(_ascii_to_petscii_screencode("@"), 0)

        # ' ' (32) -> table[32] = 0x20 (32).
        # if <= 31: +128. else if <= 63: pass.
        # So 32 remains 32.
        self.assertEqual(_ascii_to_petscii_screencode(" "), 32)

        # Invalid input
        self.assertIsNone(_ascii_to_petscii_screencode("AB"))  # Too long

    def test_rotated_rectangle_dimensions(self):
        # 0 degrees
        w, h = rotated_rectangle_dimensions(100, 50, 0)
        self.assertAlmostEqual(w, 100)
        self.assertAlmostEqual(h, 50)

        # 90 degrees
        w, h = rotated_rectangle_dimensions(100, 50, 90)
        self.assertAlmostEqual(w, 50)
        self.assertAlmostEqual(h, 100)

        # 180 degrees
        w, h = rotated_rectangle_dimensions(100, 50, 180)
        self.assertAlmostEqual(w, 100)
        self.assertAlmostEqual(h, 50)

        # 45 degrees
        # cos(45) = sin(45) ~= 0.7071
        # w = 100*0.7071 + 50*0.7071 = 150*0.7071 = 106.065
        # h = 100*0.7071 + 50*0.7071 = 106.065
        w, h = rotated_rectangle_dimensions(100, 50, 45)
        self.assertAlmostEqual(w, 106.066, places=3)
        self.assertAlmostEqual(h, 106.066, places=3)

    def test_contrast_text_color(self):
        self.assertEqual(contrast_text_color(QColor("#000000")), "#ffffff")
        self.assertEqual(contrast_text_color(QColor("#ffffff")), "#000000")
        # Very translucent black over white appears light and needs black text.
        self.assertEqual(contrast_text_color(QColor(0, 0, 0, 20)), "#000000")

    def test_text_to_qimage_handles_truncated_font_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            font_path = os.path.join(tmpdir, "truncated.bin")
            with open(font_path, "wb") as f:
                # Only 16 bytes (screen codes >= 2 are out of bounds).
                f.write(b"\xff" * 16)

            with self.assertLogs(image_utils.__name__, level="WARNING"):
                img = text_to_qimage("A", font_path, "#ff0000")

        self.assertIsNotNone(img)
        assert img is not None
        self.assertEqual(img.width(), 8)
        self.assertEqual(img.height(), 8)


if __name__ == "__main__":
    unittest.main()
