import io
import unittest
from PIL import Image
from app.media_optimizer import optimize, Policy, MediaError, MAX_BYTES


def encode(image, fmt, **options):
    out = io.BytesIO()
    image.save(out, fmt, **options)
    return out.getvalue()


class MediaTests(unittest.TestCase):
    def test_bad_input(self):
        for data in (b"", b"not an image", b"x" * (MAX_BYTES + 1)):
            with self.assertRaises(MediaError):
                optimize(data)

    def test_policy_limits(self):
        for args in ({"quality": 49}, {"format": "SVG"}, {"max_side": 9000}, {"target_kb": -1}):
            with self.assertRaises(MediaError):
                Policy(**args)

    def test_wp_preserves_format_dimensions(self):
        data = encode(Image.new("RGB", (1600, 1200), "blue"), "JPEG", quality=100)
        result = optimize(data, Policy(format="WEBP", max_side=1280, preserve_geometry=True))
        self.assertEqual((result.mime, result.width, result.height), ("image/jpeg", 1600, 1200))
        self.assertLessEqual(len(result.data), len(data))

    def test_transparency(self):
        im = Image.new("RGBA", (320, 320), (255, 0, 0, 0))
        data = encode(im, "PNG", compress_level=0)
        result = optimize(data, Policy(format="JPEG"))
        self.assertNotEqual(result.mime, "image/jpeg")
        with Image.open(io.BytesIO(result.data)) as actual:
            self.assertEqual(actual.convert("RGBA").getpixel((0, 0))[3], 0)

    def test_animation(self):
        im = Image.new("RGB", (20, 20), "red")
        data = encode(im, "GIF", save_all=True, append_images=[Image.new("RGB", (20, 20), "blue")], duration=100)
        self.assertEqual(optimize(data).data, data)

    def test_resize(self):
        data = encode(Image.new("RGB", (1800, 1000), "white"), "PNG", compress_level=0)
        result = optimize(data, Policy(max_side=1280))
        self.assertTrue(result.changed)
        self.assertEqual(result.mime, "image/jpeg")
        self.assertEqual(result.width, 1280)
        self.assertLess(len(result.data), len(data))

    def test_exif_orientation(self):
        im = Image.new("RGB", (100, 200), "blue")
        exif = Image.Exif()
        exif[274] = 6
        data = encode(im, "JPEG", exif=exif, quality=100)
        self.assertEqual(optimize(data, Policy(preserve_geometry=True)).data, data)

    def test_preview_width_and_webp(self):
        data = encode(Image.new("RGB", (2400, 1800), "blue"), "PNG", compress_level=0)
        result = optimize(data, Policy(max_side=0, max_width=1400, format="WEBP", preview_only=True))
        self.assertEqual((result.width, result.height, result.mime), (1400, 1050, "image/webp"))
        self.assertLess(len(result.data), len(data))

    def test_preview_portrait_does_not_limit_height(self):
        data = encode(Image.new("RGBA", (1000, 1900), (12, 34, 56, 100)), "PNG", compress_level=0)
        result = optimize(data, Policy(max_side=0, max_width=1400, format="WEBP", preview_only=True))
        self.assertEqual((result.width, result.height), (1000, 1900))
        with Image.open(io.BytesIO(result.data)) as actual:
            self.assertEqual(actual.convert("RGBA").getpixel((0, 0))[3], 100)

    def test_png_format_and_alpha_rules(self):
        opaque = encode(Image.new("RGB", (1600, 1200), "blue"), "PNG", compress_level=0)
        result = optimize(opaque, Policy(max_side=0, max_width=1400, format="JPEG", png_format="WEBP"))
        self.assertEqual((result.mime,result.width), ("image/webp",1400))
        transparent = encode(Image.new("RGBA", (1600, 1200), (12,34,56,100)), "PNG", compress_level=0)
        result = optimize(transparent, Policy(max_side=0, max_width=1400, format="WEBP", alpha_format="PNG"))
        self.assertEqual(result.mime, "image/png")
        with Image.open(io.BytesIO(result.data)) as actual:
            self.assertEqual(actual.convert("RGBA").getpixel((0,0))[3],100)

    def test_opaque_rgba_uses_preferred_format(self):
        data = encode(Image.new("RGBA", (1800,1200), (12,34,56,255)), "PNG", compress_level=0)
        result = optimize(data,Policy(max_side=0,max_width=1400,format="JPEG",alpha_format="PNG"))
        self.assertEqual((result.mime,result.width),("image/jpeg",1400))

    def test_no_growth(self):
        data = encode(Image.new("RGB", (2, 2), "white"), "PNG")
        self.assertLessEqual(len(optimize(data).data), len(data))


if __name__ == "__main__":
    unittest.main()
