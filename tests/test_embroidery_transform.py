# Pixem
# Copyright 2025 - Ricardo Quesada

"""Unit tests for LayerTransform affine geometry and Qt QTransform equivalence (ET-01..07)."""

import math
import os
import subprocess
import sys
import unittest

sys.path.append(os.path.join(os.path.dirname(__file__), "../src"))

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QImage, QTransform

from embroidery.transform import LayerTransform
from layer import Layer


class TestEmbroideryTransform(unittest.TestCase):
    def test_et01_identity_and_translation(self):
        tf = LayerTransform.from_layer(
            position_mm=(20.0, 15.0),
            rotation_deg=0.0,
            pixel_size_mm=(2.5, 2.5),
            image_size_px=(16, 16),
        )
        self.assertEqual(tf.local_to_world(0.0, 0.0), (20.0, 15.0))
        self.assertEqual(tf.local_to_world(40.0, 40.0), (60.0, 55.0))

    def test_et02_design_doc_30deg_worked_example(self):
        tf = LayerTransform.from_layer(
            position_mm=(20.0, 15.0),
            rotation_deg=30.0,
            pixel_size_mm=(2.5, 2.5),
            image_size_px=(16, 16),
        )
        self.assertEqual((tf.cx, tf.cy), (20.0, 20.0))
        wx, wy = tf.local_to_world(20.0, 5.0)
        self.assertAlmostEqual(wx, 47.50, delta=1e-9)
        self.assertAlmostEqual(wy, 22.00961894323342, delta=1e-9)

    def test_et03_roundtrip_all_angles_and_non_square_pixels(self):
        angles = (0, 1, 15, 30, 35, 45, 90, 135, 142, 180, 225, 270, 315, 359)
        sample_points = (
            (0.0, 0.0),
            (58 * 2.8, 0.0),
            (0.0, 47 * 1.9),
            (58 * 2.8, 47 * 1.9),
            (17.35, 41.25),
            (-5.5, 102.3),
        )
        for angle in angles:
            tf = LayerTransform.from_layer(
                position_mm=(-12.3, 45.7),
                rotation_deg=angle,
                pixel_size_mm=(2.8, 1.9),
                image_size_px=(58, 47),
            )
            for lx, ly in sample_points:
                wx, wy = tf.local_to_world(lx, ly)
                rx, ry = tf.world_to_local(wx, wy)
                self.assertAlmostEqual(rx, lx, delta=1e-9)
                self.assertAlmostEqual(ry, ly, delta=1e-9)

    def test_et04_qtransform_equivalence_and_asymmetric_l_shape(self):
        l_vertices = [
            (0.0, 0.0),
            (30.0, 0.0),
            (30.0, 10.0),
            (10.0, 10.0),
            (10.0, 40.0),
            (0.0, 40.0),
        ]
        pos = (14.5, 8.25)
        px = (3.5, 2.5)
        img = (12, 16)

        for rot in (90, 37):
            tf = LayerTransform.from_layer(
                position_mm=pos,
                rotation_deg=rot,
                pixel_size_mm=px,
                image_size_px=img,
            )
            qt_tf = QTransform()
            qt_tf.translate(pos[0] + tf.cx, pos[1] + tf.cy)
            qt_tf.rotate(rot)
            qt_tf.translate(-(pos[0] + tf.cx), -(pos[1] + tf.cy))

            for lx, ly in l_vertices:
                wx, wy = tf.local_to_world(lx, ly)
                mapped = qt_tf.map(QPointF(pos[0] + lx, pos[1] + ly))
                self.assertAlmostEqual(wx, mapped.x(), delta=1e-9)
                self.assertAlmostEqual(wy, mapped.y(), delta=1e-9)

        # Verify +90 deg rotates +X vector onto +Y vector (Y-down clockwise).
        tf_90 = LayerTransform.from_layer(
            position_mm=pos,
            rotation_deg=90.0,
            pixel_size_mm=px,
            image_size_px=img,
        )
        c_world = tf_90.local_to_world(tf_90.cx, tf_90.cy)
        x_world = tf_90.local_to_world(tf_90.cx + 10.0, tf_90.cy)
        self.assertAlmostEqual(x_world[0] - c_world[0], 0.0, delta=1e-9)
        self.assertAlmostEqual(x_world[1] - c_world[1], 10.0, delta=1e-9)

    def test_et05_qt_row_vector_delta_composition(self):
        def build_layer_qt(pos: tuple[float, float], rot: float, px: tuple[float, float], img):
            cx = img[0] * px[0] / 2.0
            cy = img[1] * px[1] / 2.0
            qt = QTransform()
            qt.translate(pos[0] + cx, pos[1] + cy)
            qt.rotate(rot)
            qt.translate(-(pos[0] + cx), -(pos[1] + cy))
            qt.translate(pos[0], pos[1])
            qt.scale(px[0], px[1])
            return qt

        img_px = (16, 12)
        t_old = build_layer_qt((10.0, 20.0), 35.0, (2.5, 1.8), img_px)
        t_new = build_layer_qt((80.0, 15.0), 142.0, (4.1, 2.3), img_px)

        t_old_inv, invertible = t_old.inverted()
        self.assertTrue(invertible)

        # Qt multiplies row vectors left-to-right: delta = T_old_inv * T_new.
        delta_row = t_old_inv * t_new
        delta_wrong_col = t_new * t_old_inv

        max_wrong_err = 0.0
        for px_pt in (
            QPointF(0.0, 0.0),
            QPointF(16.0, 0.0),
            QPointF(16.0, 12.0),
            QPointF(5.0, 7.0),
        ):
            p_old = t_old.map(px_pt)
            p_expected = t_new.map(px_pt)

            p_row = delta_row.map(p_old)
            self.assertAlmostEqual(p_row.x(), p_expected.x(), delta=1e-9)
            self.assertAlmostEqual(p_row.y(), p_expected.y(), delta=1e-9)

            p_wrong = delta_wrong_col.map(p_old)
            max_wrong_err = max(
                max_wrong_err,
                math.hypot(p_wrong.x() - p_expected.x(), p_wrong.y() - p_expected.y()),
            )
        self.assertGreater(max_wrong_err, 1.0)

    def test_et06_float_alignment_no_qimage_rounding(self):
        tf = LayerTransform.from_layer(
            position_mm=(0.0, 0.0),
            rotation_deg=0.0,
            pixel_size_mm=(2.8, 2.8),
            image_size_px=(58, 47),
        )
        self.assertAlmostEqual(tf.cx, 81.2, delta=1e-12)
        self.assertAlmostEqual(tf.cy, 65.8, delta=1e-12)
        wx, wy = tf.local_to_world(58 * 2.8, 47 * 2.8)
        self.assertAlmostEqual(wx, 162.4, delta=1e-12)
        self.assertAlmostEqual(wy, 131.6, delta=1e-12)

        # Verify exact match with Layer.is_point_inside float rect (162.4 x 131.6, never 162).
        img = QImage(58, 47, QImage.Format.Format_ARGB32)
        img.fill(QColor("black"))
        layer = Layer(img)
        layer.properties.pixel_size = (2.8, 2.8)
        layer.properties.position = (0.0, 0.0)
        layer.properties.rotation = 0
        self.assertTrue(layer.is_point_inside(QPointF(162.35, 131.55)))
        self.assertFalse(layer.is_point_inside(QPointF(162.45, 131.55)))

    def test_et07_domain_isolation_no_pyside6(self):
        src_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), "../src"))
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import sys, embroidery.transform; assert 'PySide6' not in sys.modules",
            ],
            env={**os.environ, "PYTHONPATH": src_dir},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)


if __name__ == "__main__":
    unittest.main()
