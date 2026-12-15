"""Read DSC and Matplotlib's native EPS operators. Never execute PostScript here."""
import math
import re

from fontTools.agl import toUnicode

NUM = r"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[Ee][-+]?\d+)?"


def _bbox(ps, key):
    rows = re.findall(r"(?m)^%%" + key + r":[ \t]*([^\r\n]+)", ps)
    for row in reversed(rows):
        if row.strip() != "(atend)":
            box = list(map(float, row.split()))
            if (len(box) != 4 or not all(map(math.isfinite, box))
                    or box[2] <= box[0] or box[3] <= box[1]):
                raise ValueError(f"Invalid EPS {key}")
            return box


def _fonts(prolog, body):
    # Require actual font programs, not just DSC comments or font names.
    embedded = {}
    for block in prolog.split("definefont")[:-1]:
        name = re.search(r"/FontName\s+/([^\s]+)", block)
        kind = re.search(r"/FontType\s+(\d+)\b", block)
        if not name or not kind:
            continue
        t = int(kind[1])
        if ((t == 42 and re.search(r"/sfnts\s*\[\s*<\s*[\da-fA-F]+", block))
                or (t == 3 and "/CharStrings" in block and "/BuildGlyph" in block)):
            embedded[name[1]] = t
    used = re.findall(r"/([^\s/]+)\s+(" + NUM + r")\s+selectfont\b", body)
    names = sorted({n for n, size in used})
    glyphs = re.findall(r"/([^\s/]+)\s+glyphshow\b", body)
    return {
        "font_names": names,
        "font_types": sorted({embedded[n] for n in names if n in embedded}),
        "fonts_embedded": all(n in embedded for n in names) if names else None,
        "min_font_size_pt": min((float(size) for _, size in used), default=None),
        "text": "".join(toUnicode(g) or "\ufffd" for g in glyphs),
        "notdef_count": glyphs.count(".notdef"),
    }


def _images(body):
    images = []
    for op in re.finditer(r"(?m)\s(?:color)?image[ \t]*$", body):
        # Native draw_image emits [matrix] concat, then scale, then the pixels.
        # interpolation='none' may put the entire physical size in the matrix.
        before = body[max(0, op.start() - 1024):op.start()].rsplit("gsave", 1)[-1]
        dims = re.search(r"(\d+)\s+(\d+)\s+\d+\s+\[", before)
        scale = re.search(r"(" + NUM + r")\s+(" + NUM + r")\s+scale\b", before)
        mat = re.search(r"\[([^\]]+)\]\s*concat\b", before)
        channels = re.search(r"false\s+(\d+)\s*$", before)
        mode = {1: "L", 3: "RGB", 4: "CMYK"}.get(int(channels[1]), "unknown") if channels else "L"
        w, h = map(int, dims.groups()) if dims else (None, None)
        dx = dy = None
        if dims and scale:
            a, b, c, d, _, _ = map(float, mat[1].split()) if mat else (1, 0, 0, 1, 0, 0)
            sx = math.hypot(a, b) * abs(float(scale[1]))
            sy = math.hypot(c, d) * abs(float(scale[2]))
            if sx and sy:
                dx, dy = 72 * w / sx, 72 * h / sy
        images.append(dict(width_px=w, height_px=h, dpi_x=dx, dpi_y=dy, color_mode=mode))
    return images


def _paths(body):
    # Native path coordinates are in pt. Markers and hatches scope their widths.
    current, clipped, stack, widths = 1.0, False, [], []
    vector_fill = False
    for raw in body.splitlines():
        line = raw.strip()
        if line.endswith(" setlinewidth"):
            current = float(line.split()[0])
        elif line in ("gsave", "/PaintProc {"):
            stack.append((current, clipped))
        elif line in ("grestore", "} bind") and stack:
            current, clipped = stack.pop()
        elif line == "stroke":
            widths.append(current)
        elif stack and line.endswith(" rectclip"):
            clipped = True
        elif line == "shfill" or (clipped and line == "fill"):
            # Matplotlib paints the page/panel rectangles outside data clips.
            vector_fill = True
    return widths, vector_fill


def probe(path):
    ps = path.read_text(encoding="latin-1")
    if not re.match(r"%!PS-Adobe-\S+\s+EPSF-", ps):
        raise ValueError("Missing EPS signature")
    box, hires = _bbox(ps, "BoundingBox"), _bbox(ps, "HiResBoundingBox")
    if not box:
        raise ValueError("Missing EPS BoundingBox")
    x0, y0, x1, y1 = hires or box
    prolog, sep, body = ps.partition("%%EndProlog")
    pages = re.findall(r"(?m)^%%Pages:\s*(\d+)", ps)
    result = dict(width_pt=x1-x0, height_pt=y1-y0, bbox_pt=box, hires_bbox_pt=hires,
                  pages=int(pages[-1]) if pages else None)
    if not sep or "/mpldict" not in prolog:
        # External distillers can replace all operators with aliases.
        result.update(vector=None, fonts_embedded=None, font_types=[], font_names=[],
                      min_font_size_pt=None, transparency=None, min_linewidth_pt=None,
                      color_mode=None, images=None, text=None)
        return result
    # Avoid treating the hexadecimal raster payload or comments as commands.
    body = re.sub(r"(?m)^[\da-fA-F]{16,}$|%.*$", "", body)
    result["pages"] = len(re.findall(r"\bshowpage\b", body))
    result.update(_fonts(prolog, body))
    images = _images(body)
    modes = {im["color_mode"] for im in images}
    if "setgray" in body:
        modes.add("L")
    if "setrgbcolor" in body or "/DeviceRGB" in body:
        modes.add("RGB")
    if "setcmykcolor" in body or "/DeviceCMYK" in body:
        modes.add("CMYK")
    non_gray = modes - {"L"}
    color = "mixed" if len(non_gray) > 1 else next(iter(non_gray), "L")
    widths, vector_fill = _paths(body)
    vector = bool(widths or vector_fill)
    alpha = bool(re.search(r"\bset(?:opacity|shape)?alpha\b", body))
    result.update(images=images, color_mode=color, transparency=alpha, vector=vector,
                  min_linewidth_pt=min(widths, default=None), color_spaces=sorted(modes))
    return result
