"""Read a Matplotlib PDF. Page geometry and graphic metrics refer to page one."""

from math import hypot
import re

try:
    from pypdf import PdfReader
    from pypdf.generic import ContentStream
except ImportError:
    from PyPDF2 import PdfReader
    from PyPDF2.generic import ContentStream


def _obj(value):
    return value.get_object() if hasattr(value, "get_object") else value


def _font_info(font):
    # Matplotlib's pdf.fonttype=42 is a TrueType descendant, not a /Type42 PDF font.
    desc = _obj(font.get("/DescendantFonts")) or [font]
    face = _obj(desc[0])
    kind = str(face["/Subtype"]).lstrip("/")
    name = str(face.get("/BaseFont", font.get("/BaseFont", ""))).lstrip("/")
    name = re.sub(r"^[A-Z]{6}\+", "", name)
    descriptor = _obj(face.get("/FontDescriptor")) or {}
    if kind == "Type3":
        procs = _obj(face.get("/CharProcs")) or {}
        embedded = bool(procs) and all(hasattr(_obj(v), "get_data") for v in procs.values())
    else:
        embedded = any(k in descriptor and bool(descriptor[k].get_data())
                       for k in ("/FontFile", "/FontFile2", "/FontFile3"))
    code = {"Type3": 3, "Type1": 1, "MMType1": 1, "CIDFontType0": 1,
            "TrueType": 42, "CIDFontType2": 42}.get(kind, 0)
    return name, kind, code, embedded


def _compose(a, b):
    # Only the linear part affects sizes.
    x, y, u, v = a
    p, q, r, s = map(float, b[:4])
    return x*p + u*q, y*p + v*q, x*r + u*s, y*r + v*s


def _narrowest(ctm):
    a, b, c, d = ctm
    return abs(hypot(a + d, b - c) - hypot(a - d, b + c)) / 2


def _color(space, resources):
    space = _obj(space)
    if isinstance(space, list):
        if space[0] == "/Indexed":
            return _color(space[1], resources)
        if space[0] == "/ICCBased":
            return {1: "L", 3: "RGB", 4: "CMYK"}.get(_obj(space[1])["/N"], "unknown")
        space = space[0]
    types = {"/DeviceGray": "L", "/DeviceRGB": "RGB", "/DeviceCMYK": "CMYK",
             "/CalGray": "L", "/CalRGB": "RGB"}
    if space in types:
        return types[space]
    if "/ColorSpace" in resources and space in resources["/ColorSpace"]:
        return _color(resources["/ColorSpace"][space], {})
    return "unknown"


def probe(path):
    pdf = PdfReader(str(path))
    page = pdf.pages[0]
    unit = float(page.get("/UserUnit", 1))
    width, height = float(page.mediabox.width)*unit, float(page.mediabox.height)*unit
    if int(page.get("/Rotate", 0)) % 180:
        width, height = height, width
    fonts, forms, images, colors = {}, {}, [], set()
    lines, sizes = [], []
    vector_paths, transparent = 0, False
    identity = (1., 0., 0., 1.)
    initial = dict(ctm=(unit, 0, 0, unit), lw=1., S="L", F="L", CA=1., ca=1.,
                   mask=False, render=0, clipped=False)

    def read(stream, resources, state, depth=0):
        nonlocal vector_paths, transparent
        if depth > 32:
            raise ValueError("PDF form nesting exceeds 32")
        stack, path_ops, text_matrix = [], [], identity

        def ink(stroke=False):
            nonlocal transparent
            colors.add(state["S" if stroke else "F"])
            transparent |= state["mask"] or state["CA" if stroke else "ca"] < 1

        for args, op in stream.operations:
            if op == b"q":
                stack.append(state.copy())
            elif op == b"Q":
                state = stack.pop()
            elif op == b"cm":
                state["ctm"] = _compose(state["ctm"], args)
            elif op == b"w":
                state["lw"] = float(args[0])
            elif op == b"gs":
                gs = resources["/ExtGState"][args[0]]
                for key in ("CA", "ca", "LW"):
                    if "/" + key in gs:
                        state["lw" if key == "LW" else key] = float(gs["/" + key])
                if "/SMask" in gs:
                    state["mask"] = gs["/SMask"] != "/None"
            elif op in (b"g", b"G", b"rg", b"RG", b"k", b"K", b"cs", b"CS"):
                model = {b"g": "L", b"rg": "RGB", b"k": "CMYK"}.get(op.lower())
                state["S" if op.isupper() else "F"] = model or _color(args[0], resources)
            elif op in (b"W", b"W*"):
                state["clipped"] = True
            elif op in (b"m", b"l", b"c", b"v", b"y", b"re", b"h"):
                path_ops.append(op)
            elif op in (b"n", b"S", b"s", b"f", b"F", b"f*", b"B", b"B*", b"b", b"b*"):
                stroke = op in (b"S", b"s", b"B", b"B*", b"b", b"b*")
                if stroke and path_ops:
                    ink(True)
                    if state["CA"] > 0:
                        lines.append(state["lw"] * _narrowest(state["ctm"]))
                fill = op not in (b"n", b"S", b"s")
                if fill and path_ops:
                    ink()
                # Matplotlib draws background rectangles before clipping data (e.g. bars).
                rect = path_ops in ([b"re"], [b"m", b"l", b"l", b"l", b"h"])
                visible = (stroke and state["CA"] > 0) or (
                    fill and state["ca"] > 0 and (not rect or state["clipped"]))
                if path_ops and visible:
                    vector_paths += 1
                path_ops.clear()
            elif op == b"BT":
                text_matrix = identity
            elif op == b"Tm":
                text_matrix = tuple(map(float, args[:4]))
            elif op == b"Tr":
                state["render"] = int(args[0])
            elif op == b"Tf":
                state["face"] = resources["/Font"][args[0]]
                state["size"] = float(args[1])
            elif op in (b"Tj", b"TJ", b"'", b'"') and state["render"] % 4 != 3:
                if state["render"] % 4 != 1:
                    ink()
                if state["render"] % 4 != 0:
                    ink(True)
                face = state["face"]
                if id(face) not in fonts:
                    fonts[id(face)] = _font_info(face)
                scale = hypot(*_compose(state["ctm"], text_matrix)[2:])
                sizes.append(abs(state["size"]) * scale)
            elif op == b"Do":
                obj = resources["/XObject"][args[0]]
                if obj["/Subtype"] == "/Form":
                    if id(obj) not in forms:
                        forms[id(obj)] = ContentStream(obj, pdf)
                    local = state.copy()
                    local["ctm"] = _compose(state["ctm"], obj.get("/Matrix", identity))
                    read(forms[id(obj)], _obj(obj.get("/Resources")) or resources, local, depth+1)
                elif obj["/Subtype"] == "/Image":
                    x, y = int(obj["/Width"]), int(obj["/Height"])
                    a, b, c, d = state["ctm"]
                    sx, sy = hypot(a, b), hypot(c, d)
                    mode = _color(obj.get("/ColorSpace"), resources)
                    colors.add(mode)
                    mask = any(k in obj and obj[k] != "/None" for k in ("/SMask", "/Mask"))
                    transparent |= mask or state["ca"] < 1 or state["mask"]
                    images.append(dict(width_px=x, height_px=y, color_mode=mode, mask=mask,
                                       dpi_x=x*72/sx if sx else None, dpi_y=y*72/sy if sy else None))
            elif op == b"sh":
                vector_paths += 1
                colors.add(_color(resources["/Shading"][args[0]]["/ColorSpace"], resources))
                transparent |= state["mask"] or state["ca"] < 1
            elif op == b"INLINE IMAGE":
                raise ValueError("Inline PDF image outside supported Matplotlib output")

    content = page.get_contents()
    if content is not None:
        read(ContentStream(content, pdf), page["/Resources"], initial)
    try:
        text = page.extract_text() or ""
    except Exception:
        text = None
    modes = colors - {"L"} if len(colors) > 1 else colors
    return dict(width_pt=width, height_pt=height, pages=len(pdf.pages),
                vector=bool(vector_paths), vector_paths=vector_paths,
                fonts_embedded=all(f[3] for f in fonts.values()) if fonts else None,
                font_types=sorted({f[2] for f in fonts.values()}),
                font_subtypes=sorted({f[1] for f in fonts.values()}),
                font_names=sorted({f[0] for f in fonts.values()}), text=text,
                transparency=transparent, min_linewidth_pt=min(lines, default=None),
                min_font_size_pt=min(sizes, default=None), images=images,
                color_mode=next(iter(modes)) if len(modes) == 1 else "mixed" if modes else None,
                color_spaces=sorted(colors))
