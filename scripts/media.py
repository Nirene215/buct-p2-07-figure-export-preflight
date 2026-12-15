"""Export and reopen the delivered bytes, including fresh rasterisation of vectors."""
import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter, TiffImagePlugin

from .spec import compression


def gs():
    return next((shutil.which(n) for n in ("gs", "gswin64c", "gswin32c") if shutil.which(n)), None)


def run(args, tmp):
    p = subprocess.run(args, cwd=tmp, capture_output=True, timeout=120, check=False)
    if p.returncode:
        raise RuntimeError((p.stderr or p.stdout)[-1500:].decode(errors="replace"))


def render(path, dpi):
    errors = []
    pdf = path.suffix.lower() == ".pdf"
    if pdf:
        try:
            import fitz
            with fitz.open(path) as doc:
                page = doc[0]
                pix = page.get_pixmap(matrix=fitz.Matrix(dpi/72, dpi/72), alpha=True)
                return Image.frombytes("RGBa", (pix.width, pix.height), pix.samples).convert("RGBA"), "PyMuPDF"
        except Exception as e:
            errors.append(str(e))
        try:
            import pypdfium2
            with pypdfium2.PdfDocument(str(path)) as doc:
                bitmap = doc[0].render(scale=dpi/72, fill_color=(0, 0, 0, 0))
                return bitmap.to_pil().copy(), "PDFium"
        except Exception as e:
            errors.append(str(e))
    with tempfile.TemporaryDirectory() as tmp:
        commands = []
        if gs():
            commands.append(("Ghostscript", [gs(), "-dSAFER", "-dBATCH", "-dNOPAUSE",
                "-q", "-dFirstPage=1", "-dLastPage=1", "-sDEVICE=pngalpha", f"-r{dpi}",
                "-dEPSCrop" if not pdf else "-dUseCropBox", "-sOutputFile=page.png", "-f", str(path)]))
        if pdf and shutil.which("pdftoppm"):
            commands.append(("Poppler", ["pdftoppm", "-singlefile", "-png", "-r", str(dpi), str(path), "page"]))
        for renderer, cmd in commands:
            try:
                run(cmd, tmp)
                with Image.open(Path(tmp)/"page.png") as im:
                    return im.copy(), renderer
            except Exception as e:
                errors.append(str(e))
    raise RuntimeError("No successful rendering. Install Ghostscript or a supported PDF renderer. " + " / ".join(errors))


def opaque(im, bg="white"):
    if "A" not in im.getbands():
        return im.convert("RGB")
    out = Image.new("RGB", im.size, bg)
    out.paste(im.convert("RGB"), mask=im.getchannel("A"))
    return out


def eps_color(path, mode):
    # Change only the native backend's ordinary vector colour operators.
    # Leave any unhandled shadings/images visible to the independent probe.
    s = path.read_text(encoding="latin-1")

    def replace(m):
        r, g, b = map(float, m.groups())
        if mode == "L":
            return f"{.299*r+.587*g+.114*b:.7g} setgray"
        t = max(r, g, b)
        if not t:
            return "0 0 0 1 setcmykcolor"
        return f"{1-r/t:.7f} {1-g/t:.7f} {1-b/t:.7f} {1-t:.7f} setcmykcolor"

    num = r"([0-9.+eE-]+)\s+"
    s = re.sub(num*3+r"setrgbcolor\b", replace, s)
    with path.open("w", encoding="latin-1", newline="\n") as f:
        f.write(s)


def export(fig, ref, path, cfg, dpi, alpha, bg, notes):
    fmt = cfg["format"]
    color = cfg.get("color_mode", "RGBA" if alpha and fmt == "TIFF" else "RGB")
    if fmt == "TIFF":
        if color not in ("1", "L", "LA", "RGB", "RGBA", "CMYK"):
            raise ValueError(f"Unsupported TIFF mode {color}")
        codec = cfg.get("compression", "lzw")
        codec = {"lzw": "tiff_lzw", "deflate": "tiff_adobe_deflate"}.get(codec, codec)
        if color == "CMYK":
            notes.append("Generic Pillow RGB to CMYK conversion. No press ICC proof.")
        im = ref if alpha else opaque(ref, bg)
        # A memory stream avoids platform-dependent libtiff file handles.
        im = im.convert(color)
        def encode(method):
            with io.BytesIO() as buf:
                im.save(buf, format="TIFF", dpi=(dpi, dpi), compression=method)
                return buf.getvalue()
        payload = encode(codec)
        limit = min((cfg[k]*mult for k, mult in (("max_bytes", 1), ("max_kb", 1000),
                    ("max_mb", 1000000)) if k in cfg), default=float("inf"))
        if "compression" not in cfg and len(payload) > limit:
            try:
                smaller = encode("tiff_adobe_deflate")
                if len(smaller) < len(payload):
                    payload = smaller
                    notes.append("Reduced file size with lossless Deflate. No codec specified.")
            except OSError as e:
                notes.append(f"Could not compare Deflate size: {e}")
        path.write_bytes(payload)
        return
    fig.savefig(path, format=fmt.lower(), dpi=dpi, bbox_inches=None, pad_inches=0,
                facecolor=fig.patch.get_facecolor(), edgecolor="none", transparent=False)
    if color in ("CMYK", "L"):
        if fmt == "EPS":
            eps_color(path, color)
            notes.append("EPS plain vector colours converted numerically. No press ICC proof.")
        elif gs():
            with tempfile.TemporaryDirectory() as tmp:
                strategy = "Gray" if color == "L" else "CMYK"
                run([gs(), "-dSAFER", "-dBATCH", "-dNOPAUSE", "-q", "-sDEVICE=pdfwrite",
                     f"-sColorConversionStrategy={strategy}", "-dAutoRotatePages=/None",
                     "-dDownsampleColorImages=false", "-dDownsampleGrayImages=false",
                     "-dEmbedAllFonts=true", "-sOutputFile=colour.pdf", "-f", str(path)], tmp)
                # pdfwrite rounds MediaBox to centipoints. Restore the original
                # page extent without scaling paths, text or embedded images.
                try:
                    from pypdf import PdfReader, PdfWriter
                except ImportError:
                    from PyPDF2 import PdfReader, PdfWriter
                old = PdfReader(io.BytesIO(path.read_bytes())).pages[0]
                converted = PdfReader(io.BytesIO((Path(tmp)/"colour.pdf").read_bytes())).pages[0]
                converted.mediabox = old.mediabox
                converted.cropbox = old.mediabox
                writer = PdfWriter()
                writer.add_page(converted)
                with path.open("wb") as f:
                    writer.write(f)
                notes.append("Ghostscript pdfwrite colour conversion with default profiles. Check overprints.")
        else:
            notes.append("Ghostscript unavailable for PDF colour conversion. Inspect measured color_mode.")


def read_tiff(path):
    with Image.open(io.BytesIO(path.read_bytes())) as f:
        if f.format != "TIFF":
            raise ValueError("Expected a TIFF signature")
        f.load()
        tags = f.tag_v2
        unit = int(tags.get(296, 2))
        scale = {2: 1, 3: 2.54}.get(unit)
        dx, dy = [float(tags[k])*scale if scale and tags.get(k) else None for k in (282, 283)]
        bits = tags.get(258, (1,))
        bits = [bits] if isinstance(bits, int) else list(bits)
        code = int(tags.get(259, 1))
        has_alpha = "A" in f.getbands()
        data = dict(format=f.format, width_px=f.width, height_px=f.height, dpi_x=dx, dpi_y=dy,
                    dpi=dx if dx == dy else [dx, dy], resolution_unit=unit, pages=f.n_frames,
                    width_mm=f.width*25.4/dx if dx else None, height_mm=f.height*25.4/dy if dy else None,
                    compression_tag=code, compression=compression(TiffImagePlugin.COMPRESSION_INFO.get(code, str(code))),
                    color_mode=f.mode, bits_per_sample=bits, bit_depth=bits[0] if len(set(bits)) == 1 else bits,
                    transparency=has_alpha, vector=False, images=[], renderer="Pillow")
        if has_alpha:
            data["alpha_range"] = list(f.getchannel("A").getextrema())
        return data, f.copy()


def raster_width(fig, page, bg):
    """Infer the thinnest visible Agg stroke by matching the decoded TIFF.

    Replay the identical scene, then widen just one nominal weight per trial.
    Only a weight that actually changes the file's decoded pixels counts.
    """
    from matplotlib.backends.backend_agg import RendererAgg
    from PIL import ImageChops

    candidates = set()
    limitations = set()
    trials = []

    def paint(change=None):
        r = RendererAgg(*fig.bbox.size, fig.dpi)
        def weight(x):
            if x > 0:
                candidates.add(float(x))
                if x == change:
                    return x + 72/fig.dpi
            return x

        def wrapped(method, kind):
            def draw(gc, *args, **kw):
                if kind == "draw_quad_mesh" and len(args) >= 9 and len(args[8]):
                    limitations.add("quad_mesh_edges")
                if kind == "draw_path_collection" and len(args) > 7 and len(args[7]):
                    args = (*args[:7], np.array([weight(w) for w in args[7]]), *args[8:])
                if gc.get_hatch():
                    limitations.add("hatch")
                old = gc.get_linewidth()
                gc.set_linewidth(weight(old))
                try:
                    return method(gc, *args, **kw)
                finally:
                    gc.set_linewidth(old)
            return draw
        for kind in ("draw_markers", "draw_path", "draw_path_collection", "draw_quad_mesh"):
            setattr(r, kind, wrapped(getattr(r, kind), kind))
        fig.draw(r)
        im = Image.fromarray(np.asarray(r.buffer_rgba()))
        if "A" not in page.getbands():
            im = opaque(im, bg)
        rendered = im.convert(page.mode)
        if rendered.size != page.size:
            return None
        diff = ImageChops.difference(rendered, page)
        return sum(sum(b.histogram()[1:]) for b in diff.split())

    base = paint()
    info = {"baseline_different_channels": base, "trials": trials, "unsupported": sorted(limitations)}
    if base != 0 or limitations:
        return None, info
    for w in sorted(candidates)[:12]:
        count = paint(w)
        trials.append({"candidate_pt": w, "different_channels_after_one_px_increase": count})
        if count:
            return w, info
    return None, info


def inspect(path, fmt, render_dpi):
    if fmt == "TIFF":
        return read_tiff(path)
    if fmt == "PDF":
        from .pdf_probe import probe
        with path.open("rb") as f:
            if f.read(5) != b"%PDF-":
                raise ValueError("Missing PDF signature")
    else:
        from .eps_probe import probe
    data = probe(path)
    data.update(format=fmt, width_mm=data["width_pt"]*25.4/72, height_mm=data["height_pt"]*25.4/72)
    try:
        page, data["renderer"] = render(path, render_dpi)
        data["render_dpi"] = render_dpi
        return data, page
    except Exception as e:
        data["render_error"] = str(e)
        return data, None


def visual(im, source, data, cfg):
    """Compare position of visible ink with an independent pre-export Agg view."""
    a = opaque(im)
    b = opaque(source)
    if cfg.get("color_mode") in ("L", "1", "LA"):
        b = b.convert("L").convert("RGB")
    corners = [(0, 0), (a.width-1, 0), (0, a.height-1), (a.width-1, a.height-1)]
    data["corner_rgb"] = [list(a.getpixel(c)) for c in corners]
    if "A" in im.getbands():
        data["transparent_background"] = all(im.getpixel(c)[-1] < 255 for c in corners)
    elif data["format"] != "PDF" or data["renderer"] != "Poppler":
        data["transparent_background"] = False
    target = cfg.get("background")
    if isinstance(target, str) and target.lower() not in ("none", "transparent"):
        data["background"] = "#%02x%02x%02x" % tuple(data["corner_rgb"][0])

    def ink(rgb):
        pix = np.asarray(rgb, dtype=np.int16)
        bg = np.median(pix[[0, -1, 0, -1], [0, 0, -1, -1]], axis=0).astype(np.int16)
        return np.max(np.abs(pix-bg), axis=2) > 32

    # Compare at a common sampling grid. This is never used to write artwork.
    w, h = a.size
    aspect_error = abs(w/h - b.width/b.height)/(b.width/b.height)
    ratio = min(1, 1400/max(w, h))
    size = (max(1, round(w*ratio)), max(1, round(h*ratio)))
    actual = ink(a.resize(size, Image.Resampling.LANCZOS))
    expect = ink(b.resize(size, Image.Resampling.LANCZOS))
    bbox = Image.fromarray(actual).getbbox()
    data["ink_bbox_preview_px"] = bbox
    data["preview_px"] = size
    data["render_px"] = [w, h]
    data["nonblank"] = bool(bbox)
    if bbox and data["width_mm"] and data["height_mm"]:
        x0, y0, x1, y1 = bbox
        data["margin_mm"] = min(min(x0, size[0]-x1)*data["width_mm"]/size[0],
                                min(y0, size[1]-y1)*data["height_mm"]/size[1])

    def coverage(mask, other):
        if not mask.any():
            return 0.0
        grown = Image.fromarray(other.astype("uint8")*255).filter(ImageFilter.MaxFilter(7))
        return round(float((np.asarray(grown)[mask] > 0).mean()), 5)
    data["ink_recall"] = coverage(expect, actual)
    data["ink_precision"] = coverage(actual, expect)
    data["render_aspect_error"] = aspect_error
    data["visual_match"] = bool(aspect_error < 0.015 and min(data["ink_recall"], data["ink_precision"]) >= .85)
