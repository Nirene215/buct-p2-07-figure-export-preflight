"""Use only reopened-file measurements for the technical comparisons."""
import re

from matplotlib.colors import to_rgb


def compare(spec, extra, measured, source, notes):
    checks = {}

    def check(k, required, actual, passed=None, **more):
        checks[k] = {"required": required, "measured": actual,
                     "pass": bool(actual == required if passed is None else passed), **more}

    m = measured
    fmt = m["format"]
    images = m.get("images")
    tiff = fmt == "TIFF"
    check("readable", True, bool(m.get("renderer")))
    check("pages", spec.get("pages", 1), m.get("pages"))
    check("nonblank", True, m.get("nonblank"))
    check("visual_match", True, m.get("visual_match"), method="ink recall & precision >= 0.85, aspect error < 1.5%")
    check("outside_canvas", [], source["outside_canvas"], method="Agg text and legend bounds before export")
    check("glyph_warnings", [], source["glyph_warnings"], method="final drawing and export diagnostics")
    if "flatten_changed_fraction" in source:
        fraction = source["flatten_changed_fraction"]
        check("flatten_changed_fraction", "<= 0.001", fraction, fraction <= .001,
              method="pre-export Agg pixels changing by >16/255 in any RGB channel")
        if fraction > .001:
            notes.append("Substantial layer differences after flattening. Review overlaps before delivery.")
    if "notdef_count" in m:
        check("notdef_count", 0, m["notdef_count"])
    if "margin_mm" not in spec:
        check("ink_touches_edge", False, m["margin_mm"] <= 0 if m.get("margin_mm") is not None else None,
              method="visible ink at the edge of the rendered page")
    if tiff:
        check("resolution_tags", True, all(m.get(k) for k in ("dpi_x", "dpi_y")))
    else:
        if "fonts_embedded" not in spec and source["visible_text_count"]:
            check("fonts_embedded", True, m.get("fonts_embedded"))
        if "vector" not in spec and source["has_lines"]:
            check("vector", True, m.get("vector"))
    if m.get("file_size_bytes"):
        check("file_size_bytes", ">0", m["file_size_bytes"], True)

    def image_resolution(k, value):
        if images is None:
            check(k, value, None, False)
            return
        if not images:
            check(k, value, None, True, applicable=False, reason="No embedded raster images. No global vector-page DPI.")
            return
        samples = [im.get(axis) for im in images for axis in ("dpi_x", "dpi_y")]
        dpi = min(samples) if all(samples) else None
        tol = spec.get("dpi_tolerance", 0.01)
        check(k, value, dpi, dpi is not None and dpi >= value-tol, tolerance=tol,
              method="minimum placed image dpi, both axes")

    for k, req in spec.items():
        val = m.get(k)
        if k in ("dpi_tolerance", "tolerance_mm", "pages", "readable"):
            continue
        if k in ("width_mm", "height_mm"):
            dpi = m.get("dpi_x" if k == "width_mm" else "dpi_y")
            tol = spec.get("tolerance_mm", 12.7/dpi + 1e-6 if tiff and dpi else 0.001)
            check(k, req, val, val is not None and abs(val-req) <= tol+1e-8, tolerance_mm=tol)
        elif k in ("dpi", "min_dpi", "min_image_dpi"):
            if tiff:
                ds = [m["dpi_x"], m["dpi_y"]]
                tol = spec.get("dpi_tolerance", 0.01)
                ok = all(d and (abs(d-req) <= tol if k == "dpi" else d >= req-tol) for d in ds)
                check(k, req, m["dpi"], ok, tolerance=tol)
            else:
                image_resolution(k, req)
        elif k.startswith("max_") and k != "max_images":
            div = {"max_mb": 1_000_000, "max_kb": 1000, "max_bytes": 1}[k]
            actual = m["file_size_bytes"]/div
            check(k, req, actual, actual <= req)
        elif k == "max_images":
            check(k, req, len(images) if images is not None else None, images is not None and len(images) <= req)
        elif k in ("min_linewidth_pt", "min_font_size_pt", "margin_mm"):
            method = {"method": "decoded pixel match and stroke perturbation, estimated pt"} if tiff and k == "min_linewidth_pt" else {}
            check(k, req, val, val is not None and val+1e-7 >= req, **method)
            if val is None and tiff:
                notes.append(k + " is not recoverable from TIFF as a global vector property.")
        elif k == "font_type":
            types = m.get("font_types")
            check(k, req, types, types == [req] and bool(m["fonts_embedded"]))
        elif k == "font_family":
            def norm(s):
                return re.sub(r"[^a-z0-9一-龥]", "", s.lower())
            want = [req] if isinstance(req, str) else req
            names = m.get("font_names") or []
            check(k, req, names, bool(names) and all(any(norm(r) in norm(n) for r in want) for n in names))
        elif k == "no_type3":
            types = m.get("font_types")
            check(k, req, types, not req or bool(types) and 3 not in types)
        elif k in ("allow_transparency", "flatten_transparency"):
            actual = m.get("transparency")
            constrained = (k == "allow_transparency") != req
            check(k, req, actual, actual is not None and (not constrained or not actual),
                  method="measured presence of transparency")
        elif k == "required_text":
            values = [req] if isinstance(req, str) else req
            found = [v for v in values if re.sub(r"\s+", "", v) in re.sub(r"\s+", "", m.get("text") or "")]
            check(k, values, found if m.get("text") is not None else None, bool(m.get("text")) and found == values)
        elif k == "background":
            if str(req).lower() in ("transparent", "none"):
                check(k, req, m.get("transparent_background"), m.get("transparent_background") is True)
            else:
                expected = [round(p*255) for p in to_rgb(req)]
                corners = m.get("corner_rgb")
                ok = corners and all(max(abs(x-y) for x, y in zip(c, expected)) <= 3 for c in corners)
                check(k, req, corners, bool(ok and m.get("transparent_background") is not True))
        else:
            check(k, req, val)
    for name, value in extra.items():
        check("unmapped." + name, value, None, False, reason="Unmapped requirement. Review the case specification.")
    return checks
