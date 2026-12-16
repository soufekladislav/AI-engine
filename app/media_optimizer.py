"""Fresh Media: bounded image transformation; called only by a CLI worker."""
from dataclasses import dataclass
from io import BytesIO
import warnings

MAX_BYTES = 16 * 1024 * 1024
MAX_PIXELS = 20_000_000
FORMATS = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "GIF": "image/gif"}


class MediaError(ValueError):
    pass


@dataclass(frozen=True)
class Policy:
    quality: int = 82
    max_side: int = 1920
    target_kb: int = 250
    format: str = "auto"
    preserve_geometry: bool = False
    max_width: int = 0
    preview_only: bool = False
    png_format: str = "inherit"
    alpha_format: str = "auto"
    request_signature: str = ""

    def __post_init__(self):
        if type(self.quality) is not int or not 50 <= self.quality <= 100:
            raise MediaError("invalid quality")
        if type(self.max_side) is not int or self.max_side not in (0, 1280, 1920, 2560):
            raise MediaError("invalid max_side")
        if type(self.target_kb) is not int or self.target_kb not in (0, 150, 250, 500):
            raise MediaError("invalid target_kb")
        if self.format not in ("auto", "original", "JPEG", "WEBP", "PNG"):
            raise MediaError("invalid format")
        if type(self.preserve_geometry) is not bool or type(self.preview_only) is not bool:
            raise MediaError("invalid geometry or preview flag")
        if type(self.max_width) is not int or self.max_width not in (0, 800, 1200, 1400, 1600, 1920, 2560):
            raise MediaError("invalid max_width")
        if self.png_format not in ("inherit", "original", "JPEG", "WEBP", "PNG"):
            raise MediaError("invalid png_format")
        if self.alpha_format not in ("auto", "original", "PNG", "WEBP"):
            raise MediaError("invalid alpha_format")
        if not isinstance(self.request_signature, str) or len(self.request_signature) > 64:
            raise MediaError("invalid request signature")


@dataclass(frozen=True)
class Result:
    data: bytes
    mime: str
    width: int
    height: int
    changed: bool
    reason: str


def optimize(data: bytes, policy: Policy = Policy()) -> Result:
    # Pillow and its process-global image settings are used only by the CLI worker.
    from PIL import Image, ImageOps, UnidentifiedImageError
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    if not data or len(data) > MAX_BYTES:
        raise MediaError("invalid input size")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(data), formats=list(FORMATS)) as probe:
                fmt, width, height = probe.format, probe.width, probe.height
                if width * height > MAX_PIXELS:
                    raise MediaError("pixel limit")
                probe.verify()
            with Image.open(BytesIO(data), formats=list(FORMATS)) as source:
                original = Result(data, FORMATS[fmt], width, height, False, "unchanged")
                if getattr(source, "is_animated", False) or fmt == "GIF":
                    # Never silently discard frames; unchanged animated files are valid results.
                    return Result(data, original.mime, width, height, False, "animation preserved")
                source.load()
                orientation = source.getexif().get(274, 1)
                # Re-encoding a WP asset with EXIF rotation can invalidate existing metadata.
                if policy.preserve_geometry and orientation != 1:
                    return Result(data, original.mime, width, height, False, "orientation preserved")
                image = ImageOps.exif_transpose(source)
                # RGBA is often an entirely opaque AI-generated PNG. Inspect the
                # alpha channel rather than treating the channel's existence as transparency.
                alpha = False
                if "A" in image.getbands() or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    alpha = rgba.getchannel("A").getextrema()[0] < 255
                    if alpha:
                        image = rgba
                    else:
                        image = rgba.convert("RGB")
                if policy.preserve_geometry:
                    output_format = fmt
                elif policy.format == "original":
                    output_format = fmt
                elif policy.format == "auto":
                    output_format = "WEBP" if alpha else "JPEG"
                else:
                    output_format = policy.format
                if not policy.preserve_geometry:
                    if fmt == "PNG" and not alpha and policy.png_format != "inherit":
                        output_format = fmt if policy.png_format == "original" else policy.png_format
                    if alpha and policy.alpha_format != "auto":
                        output_format = fmt if policy.alpha_format == "original" else policy.alpha_format
                if alpha and output_format == "JPEG":
                    output_format = "PNG"
                if not policy.preserve_geometry and policy.max_side:
                    image.thumbnail((policy.max_side, policy.max_side), Image.Resampling.LANCZOS)
                if not policy.preserve_geometry and policy.max_width and image.width > policy.max_width:
                    height = max(1, round(image.height * policy.max_width / image.width))
                    image = image.resize((policy.max_width, height), Image.Resampling.LANCZOS)
                image = image.convert("RGBA" if alpha else "RGB")
                # Keep the embedded color profile where conversion does not change color space.
                icc = source.info.get("icc_profile") if source.mode in ("RGB", "RGBA") else None
                if icc and len(icc) > 1024 * 1024:
                    icc = None
                def encode(quality):
                    out = BytesIO()
                    opts = {"icc_profile": icc} if icc else {}
                    if output_format == "JPEG":
                        opts.update(quality=quality, optimize=True, progressive=True)
                    elif output_format == "WEBP":
                        opts.update(quality=quality, method=3)
                    else:
                        opts.update(compress_level=6)
                    image.save(out, output_format, **opts)
                    return out.getvalue()

                # At most five encodes, never lower quality than 50.
                best = encode(policy.quality)
                target = policy.target_kb * 1024
                if target and output_format in ("JPEG", "WEBP") and len(best) > target:
                    high, low = policy.quality - 1, 50
                    for _ in range(4):
                        if low > high:
                            break
                        quality = (low + high) // 2
                        candidate = encode(quality)
                        if len(candidate) <= target:
                            best = candidate
                            low = quality + 1
                        else:
                            if len(best) > target and len(candidate) < len(best):
                                best = candidate
                            high = quality - 1
                if len(best) >= len(data):
                    return original
                if policy.preserve_geometry and (image.width, image.height) != (width, height):
                    return original
                # Preserve actual output type, never infer MIME from requested format.
                with Image.open(BytesIO(best)) as check:
                    check.verify()
                return Result(best, FORMATS[output_format], image.width, image.height, True, "optimized")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError,
            Image.DecompressionBombWarning, SyntaxError) as exc:
        raise MediaError("invalid or unsupported image") from exc
