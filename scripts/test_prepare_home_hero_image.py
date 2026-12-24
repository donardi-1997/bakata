import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from PIL import Image

SPEC = importlib.util.spec_from_file_location("prep", Path(__file__).with_name("prepare-home-hero-image.py"))
prep = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(prep)


def gradient(path: Path, size):
    im = Image.new("RGB", size)
    px = im.load()
    for x in range(size[0]):
        for y in range(size[1]):
            px[x, y] = (x * 255 // size[0], y * 255 // size[1], 120)
    im.save(path)


class PrepareHeroImageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())

    def test_every_variant_has_its_exact_size_and_budget(self):
        src = self.tmp / "wide.png"
        gradient(src, (1671, 941))
        out = prep.prepare("fuente", {v: src for v in prep.TARGETS}, self.tmp / "out")
        self.assertEqual([r[0] for r in out], [f"hero-fuente-{v}.webp" for v in prep.TARGETS])
        for (name, _, nbytes, _), (size, limit_kb, _) in zip(out, prep.TARGETS.values()):
            with Image.open(self.tmp / "out" / name) as im:
                self.assertEqual(im.size, size)
            self.assertLessEqual(nbytes, limit_kb * 1024)
        self.assertLess(out[0][3], prep.MAX_CROP)      # 16:9 source fits desktop
        self.assertGreater(out[3][3], prep.MAX_CROP)   # and is reported as cropped for mobile

    def test_portrait_keeps_the_bottom_of_a_tall_source(self):
        src = self.tmp / "tall.png"
        im = Image.new("RGB", (1086, 1448), (10, 10, 10))
        im.paste((250, 250, 250), (0, 1100, 1086, 1448))
        im.save(src)
        prep.prepare("regadera", {"portrait": src}, self.tmp / "out")
        with Image.open(self.tmp / "out" / "hero-regadera-portrait.webp") as out:
            self.assertGreater(out.getpixel((450, 1100))[0], 200)

    def test_rejects_bad_input_and_writes_nothing_when_a_variant_fails(self):
        src = self.tmp / "a.png"
        gradient(src, (400, 400))
        for slot, variants in (("otro", {"desktop": src}), ("fuente", {"otra": src}), ("fuente", {})):
            with self.assertRaises(ValueError):
                prep.prepare(slot, variants, self.tmp / "out")
        with self.assertRaises(ValueError):
            prep.encode(Image.effect_noise((900, 1125), 120).convert("RGB"), 5)
        with self.assertRaises(OSError):
            prep.prepare("fuente", {"desktop": src, "mobile": self.tmp / "missing.png"}, self.tmp / "out")
        self.assertFalse((self.tmp / "out").exists())

    def test_cli_rejects_a_repeated_variant_and_keeps_the_existing_file(self):
        first, second, out = self.tmp / "red.png", self.tmp / "blue.png", self.tmp / "out"
        Image.new("RGB", (160, 90), "red").save(first)
        Image.new("RGB", (160, 90), "blue").save(second)
        prep.prepare("fuente", {"desktop": first}, out)
        before = (out / "hero-fuente-desktop.webp").read_bytes()
        self.assertEqual(prep.main(["--slot", "fuente", "--out", str(out), "--variant", f"desktop={first}",
                                    "--variant", f"desktop={second}"]), 2)
        self.assertEqual((out / "hero-fuente-desktop.webp").read_bytes(), before)

    def test_blocked_destination_changes_nothing(self):
        src, out = self.tmp / "a.png", self.tmp / "out"
        Image.new("RGB", (160, 90), "red").save(src)
        prep.prepare("fuente", {"desktop": src}, out)
        before = (out / "hero-fuente-desktop.webp").read_bytes()
        Image.new("RGB", (160, 90), "blue").save(src)
        (out / "hero-fuente-mobile.webp").mkdir()
        with self.assertRaises(ValueError):
            prep.prepare("fuente", {"desktop": src, "mobile": src}, out)
        self.assertEqual((out / "hero-fuente-desktop.webp").read_bytes(), before)
        self.assertEqual(len(list(out.iterdir())), 2)

    def test_failure_on_the_second_file_restores_the_first(self):
        src, out = self.tmp / "a.png", self.tmp / "out"
        Image.new("RGB", (160, 90), "red").save(src)
        variants = {"desktop": src, "mobile": src}
        prep.prepare("fuente", variants, out)
        before = {p.name: p.read_bytes() for p in out.iterdir()}
        Image.new("RGB", (160, 90), "blue").save(src)
        desktop, alias, stamp = out / "hero-fuente-desktop.webp", self.tmp / "link.webp", 1_600_000_000_000_000_000
        os.link(desktop, alias)
        os.utime(desktop, ns=(stamp, stamp))
        real = prep.os.replace

        def locked(source, target):
            if str(source).endswith("-mobile.webp"):
                raise PermissionError("file in use")
            real(source, target)

        with mock.patch.object(prep.os, "replace", locked), self.assertRaises(PermissionError):
            prep.prepare("fuente", variants, out)
        self.assertEqual({p.name: p.read_bytes() for p in out.iterdir()}, before)
        self.assertTrue(desktop.samefile(alias))  # the original file came back, not a copy
        self.assertEqual(desktop.stat().st_mtime_ns, stamp)

    def test_phone_photo_rotation_is_applied_before_cropping(self):
        src = self.tmp / "phone.jpg"
        im = Image.new("RGB", (1250, 1000), (10, 10, 10))
        im.paste((250, 250, 250), (0, 0, 200, 1000))  # left strip = top strip once rotated clockwise
        exif = Image.Exif()
        exif[0x0112] = 6
        im.save(src, exif=exif)
        (_, _, _, gap), = prep.prepare("regadera", {"portrait": src}, self.tmp / "out")
        self.assertLess(gap, prep.MAX_CROP)
        with Image.open(self.tmp / "out" / "hero-regadera-portrait.webp") as out:
            self.assertGreater(out.getpixel((450, 40))[0], 200)
            self.assertLess(out.getpixel((450, 1000))[0], 60)


if __name__ == "__main__":
    unittest.main()
