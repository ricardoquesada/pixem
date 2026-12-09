import os
import sys
import tempfile
import unittest

# Ensure src is in path
sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QRect
from PySide6.QtGui import QColor, QImage

import image_utils
from image_utils import (
    _ascii_to_petscii_screencode,
    base64_string_to_qimage,
    contrast_text_color,
    crop_image_to_content,
    find_content_crop_rect,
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

    def test_find_content_crop_rect_and_crop_transparent_margins(self):
        img = QImage(8, 7, QImage.Format.Format_ARGB32)
        # Fill transparent pixels with dirty RGB values to verify alpha==0 is ignored.
        img.fill(QColor(12, 34, 56, 0))
        img.setPixelColor(2, 1, QColor("#ff0000"))
        img.setPixelColor(5, 4, QColor("#00ff00"))

        crop_rect = find_content_crop_rect(img)
        self.assertEqual(crop_rect, QRect(2, 1, 4, 4))

        cropped = crop_image_to_content(img)
        self.assertEqual(cropped.size(), crop_rect.size())
        self.assertEqual(cropped.pixelColor(0, 0), QColor("#ff0000"))
        self.assertEqual(cropped.pixelColor(3, 3), QColor("#00ff00"))

    def test_find_content_crop_rect_solid_border_and_edge_cases(self):
        # Matching opaque white border around inner artwork.
        img = QImage(6, 6, QImage.Format.Format_RGB888)
        img.fill(QColor("#ffffff"))
        img.setPixelColor(1, 2, QColor("#112233"))
        img.setPixelColor(3, 4, QColor("#445566"))

        crop_rect = find_content_crop_rect(img)
        self.assertEqual(crop_rect, QRect(1, 2, 3, 3))
        cropped = crop_image_to_content(img)
        self.assertEqual(cropped.format(), QImage.Format.Format_RGB888)
        self.assertEqual(cropped.width(), 3)
        self.assertEqual(cropped.height(), 3)
        self.assertEqual(cropped.pixelColor(0, 0), QColor("#112233"))

        # Transparent edge on top/left/bottom while artwork touches right edge.
        partial = QImage(5, 4, QImage.Format.Format_ARGB32)
        partial.fill(QColor(0, 0, 0, 0))
        partial.setPixelColor(4, 1, QColor("#ffaa00"))
        self.assertEqual(find_content_crop_rect(partial), QRect(4, 1, 1, 1))

        # Tightly cropped image (all four corners differ / non-matching edges).
        tight = QImage(3, 3, QImage.Format.Format_ARGB32)
        tight.fill(QColor("#111111"))
        tight.setPixelColor(0, 0, QColor("#ff0000"))
        tight.setPixelColor(2, 0, QColor("#00ff00"))
        tight.setPixelColor(0, 2, QColor("#0000ff"))
        tight.setPixelColor(2, 2, QColor("#ffff00"))
        self.assertEqual(find_content_crop_rect(tight), QRect(0, 0, 3, 3))
        self.assertEqual(crop_image_to_content(tight).size(), tight.size())

        # Completely transparent and completely solid images return None (no empty crop).
        all_transparent = QImage(4, 4, QImage.Format.Format_ARGB32)
        all_transparent.fill(QColor(0, 0, 0, 0))
        self.assertIsNone(find_content_crop_rect(all_transparent))
        self.assertEqual(crop_image_to_content(all_transparent).size(), all_transparent.size())

        all_solid = QImage(4, 4, QImage.Format.Format_ARGB32)
        all_solid.fill(QColor("#336699"))
        self.assertIsNone(find_content_crop_rect(all_solid))
        self.assertEqual(crop_image_to_content(all_solid).size(), all_solid.size())

        # Null image returns None / null copy.
        self.assertIsNone(find_content_crop_rect(QImage()))
        self.assertTrue(crop_image_to_content(QImage()).isNull())

        # 1px strip with transparent ends and Indexed8 format conversion.
        strip = QImage(5, 1, QImage.Format.Format_ARGB32)
        strip.fill(QColor(0, 0, 0, 0))
        strip.setPixelColor(2, 0, QColor("#abcdef"))
        self.assertEqual(find_content_crop_rect(strip), QRect(2, 0, 1, 1))

        indexed = img.convertToFormat(QImage.Format.Format_Indexed8)
        self.assertEqual(find_content_crop_rect(indexed), QRect(1, 2, 3, 3))


if __name__ == "__main__":
    unittest.main()
