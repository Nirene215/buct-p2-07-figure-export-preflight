"""Read a case without silently accepting unknown technical constraints."""
import math
import re
from pathlib import Path


def key(s):
    s = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(s))
    return re.sub(r"[^a-z0-9一-龥]+", "_", s.lower()).strip("_")


def flag(v):
    if isinstance(v, bool):
        return v
    s = key(v)
    if s in ("1", "true", "yes", "on", "required", "embed", "preserve", "keep", "preserve_alpha",
             "embedded", "transparent", "allow", "allowed", "是"):
        return True
    if s in ("0", "false", "no", "off", "none", "forbid", "forbidden", "disallow",
             "opaque", "flatten", "flattened", "flatten_white", "flatten_on_white", "flatten_to_white", "no_alpha",
             "white", "remove", "disabled", "否"):
        return False
    raise ValueError(f"Unrecognized boolean or policy: {v!r}")


def num(v):
    if isinstance(v, bool):
        raise ValueError(f"Expected a number, got {v}")
    x = float(re.sub(r"(?i)\s*(mm|cm|inches|inch|in|pt|px|dpi|ppi|[kmg]?i?b)\s*$", "", str(v)))
    if not math.isfinite(x) or x < 0:
        raise ValueError(f"Invalid dimension or threshold: {v}")
    return x


def mode(v):
    s = key(v).replace("_", "")
    return {"GREY": "L", "GRAY": "L", "GRAY8": "L", "GREYSCALE": "L",
            "GRAYSCALE": "L", "GRAYSCALE8": "L", "DEVICEGRAY": "L",
            "DEVICERGB": "RGB", "DEVICECMYK": "CMYK", "BITONAL": "1",
            "BILEVEL": "1", "MONOCHROME": "1"}.get(s.upper(), s.upper())


def compression(v):
    s = key(v)
    return {"tiff_lzw": "lzw", "none": "raw", "no": "raw", "uncompressed": "raw",
            "tiff_adobe_deflate": "deflate", "adobe_deflate": "deflate", "tiff_deflate": "deflate",
            "zip": "deflate", "zlib": "deflate", "pack_bits": "packbits",
            "ccitt_group_4": "group4"}.get(s, s)


ALIASES = {
    "file_name": "filename output_filename output_file_name",
    "format": "file_format output_format fmt",
    "width_mm": "target_width_mm figure_width_mm physical_width_mm",
    "height_mm": "target_height_mm figure_height_mm physical_height_mm",
    "width_px": "pixel_width pixels_x", "height_px": "pixel_height pixels_y",
    "dpi": "resolution resolution_dpi target_dpi raster_dpi export_dpi ppi rasterization_dpi",
    "min_dpi": "minimum_dpi min_resolution_dpi",
    "min_image_dpi": "min_effective_dpi min_raster_dpi min_embedded_dpi min_embedded_image_dpi min_image_ppi",
    "color_mode": "colour_mode color_space colour_space colorspace mode",
    "compression": "tiff_compression compression_type",
    "min_linewidth_pt": "min_line_width_pt min_stroke_width_pt min_line_weight_pt min_line_pt min_linewidth min_line_width minimum_linewidth_pt minimum_line_width_pt",
    "min_font_size_pt": "min_font_pt min_fontsize_pt minimum_font_size_pt min_font_size",
    "font_family": "font_name font",
    "font_type": "fonttype pdf_fonttype ps_fonttype pdf_font_type ps_font_type",
    "fonts_embedded": "embed_fonts embed_all_fonts embedded_fonts font_embedding font_embedded require_embedded_fonts require_fonts_embedded fonts_must_be_embedded",
    "no_type3": "no_type_3 forbid_type3_fonts forbid_type3 disallow_type3 no_type3_fonts",
    "vector": "require_vector require_vector_content vector_required vector_content preserve_vector preserve_vectors keep_vector must_be_vector preserve_vector_elements",
    "max_images": "max_image_count max_raster_images",
    "transparent_background": "transparent background_transparent",
    "transparency": "alpha has_alpha transparency_mode transparency_policy transparency_handling alpha_policy",
    "allow_transparency": "transparency_allowed allow_alpha alpha_allowed",
    "flatten_transparency": "flatten_alpha no_transparency forbid_transparency remove_transparency",
    "background": "background_color facecolor matte",
    "max_bytes": "max_size_bytes max_file_bytes max_file_size_bytes file_size_limit_bytes size_limit_bytes",
    "max_kb": "max_size_kb max_file_size_kb max_file_kb file_size_limit_kb",
    "max_mb": "max_size_mb max_file_size_mb max_file_mb file_size_limit_mb",
    "bit_depth": "bits_per_sample bits_per_channel",
    "required_text": "required_labels required_texts required_strings expected_text must_contain_text",
    "tolerance_mm": "size_tolerance_mm dimension_tolerance_mm physical_tolerance_mm",
    "dpi_tolerance": "tolerance_dpi",
    "margin_mm": "safe_margin_mm min_margin_mm",
    "readable": "renderable must_render",
    "file_size_bytes": "", "pages": "page_count",
}
LOOKUP = {alt: name for name, aliases in ALIASES.items() for alt in [name, *aliases.split()]}
CONTAINERS = {"requirements", "spec", "export", "output", "target", "artwork", "figure", "technical",
              "constraints", "checks", "size", "physical_size", "dimensions", "page", "tiff", "pdf",
              "eps", "fonts", "font", "line", "lines", "raster", "image", "file", "color", "canvas",
              "vector", "transparency", "compression", "resolution", "file_size", "tolerances"}
META = {"case_id", "task_id", "description", "notes", "title", "output_contract", "metadata", "id",
        "task", "plot_script", "script", "name", "schema_version", "version", "comment", "comments"}


def parse(raw):
    if not isinstance(raw, dict):
        raise ValueError("Expected a JSON object")
    spec, unknown, origins = {}, {}, {}

    def put(k, value, path):
        if k in spec and value != spec[k]:
            raise ValueError(f"Conflicting {k}: {spec[k]!r} and {value!r}")
        spec[k] = value
        origins[k] = path

    def walk(obj, prefix="", parent=""):
        for field, v in obj.items():
            path = prefix + field
            k = key(field)
            if v is None or (k in META and not parent):
                continue
            if isinstance(v, dict):
                if k in ("size_mm", "dimensions_mm", "physical_size_mm", "page_size_mm",
                         "size_in", "size_inches", "size_px"):
                    u = k.split("_")[-1]
                    walk({a + "_" + u if a in ("width", "height") else a: b
                          for a, b in v.items()}, path + ".", "size")
                    continue
                if k in CONTAINERS and not ("required" in v or "value" in v):
                    walk(v, path + ".", k)
                    continue
                if set(v) <= {"value", "required", "unit", "tolerance"}:
                    if "tolerance" in v:
                        if k in ("width_mm", "height_mm", "dpi"):
                            put("dpi_tolerance" if k == "dpi" else "tolerance_mm", num(v["tolerance"]), path)
                        else:
                            unknown[path + ".tolerance"] = v["tolerance"]
                    if "unit" in v and k in ("width", "height"):
                        k += "_" + key(v["unit"])
                    v = v.get("value", v.get("required"))
                else:
                    unknown[path] = v
                    continue
            if k in ("size_mm", "physical_size_mm", "dimensions_mm", "size_inches", "size_px") and isinstance(v, list) and len(v) == 2:
                u = k.split("_")[-1]
                walk({"width_" + u: v[0], "height_" + u: v[1]}, path + ".", "size")
                continue
            if parent in ("font", "fonts"):
                k = {"embed": "fonts_embedded", "embedded": "fonts_embedded", "type": "font_type",
                     "family": "font_family", "min_size_pt": "min_font_size_pt"}.get(k, k)
            if parent == "transparency":
                k = {"allowed": "allow_transparency", "flatten": "flatten_transparency",
                     "policy": "transparency", "mode": "transparency"}.get(k, k)
            if parent in ("line", "lines") and k == "min_width_pt":
                k = "min_linewidth_pt"
            if k in ("width", "height"):
                unit = obj.get("unit", obj.get("units", ""))
                match = re.search(r"(mm|cm|inches|inch|in|pt|px)$", str(v), re.I)
                k += "_" + key(match[0] if match else unit)
            if k in ("unit", "units") and ("width" in obj or "height" in obj):
                continue
            dim = re.fullmatch(r"(width|height)_(inches|inch|in|cm|pt)", k)
            if dim:
                v = num(v) * {"cm": 10, "pt": 25.4 / 72}.get(dim[2], 25.4)
                k = dim[1] + "_mm"
            if k in ("allow_type3", "allow_type_3", "allow_type3_fonts"):
                k, v = "no_type3", not flag(v)
            if k in ("allow_raster", "allow_rasterization", "allow_raster_images"):
                if flag(v):
                    continue
                k, v = "max_images", 0
            if k in ("max_file_size", "max_size", "file_size_limit"):
                m = re.search(r"([km]?b)$", str(v), re.I)
                if m:
                    k = "max_" + {"b": "bytes", "kb": "kb", "mb": "mb"}[m[1].lower()]
            k = LOOKUP.get(k, k)
            if k == "transparency" and key(v) in ("allowed", "allow", "optional"):
                k, v = "allow_transparency", True
            if k == "transparency" and key(v) in ("flatten_white", "flatten_on_white", "flatten_to_white"):
                put("background", "white", path)
            if k not in ALIASES:
                unknown[path] = v
            elif k == "format":
                put(k, "TIFF" if key(v) == "tif" else str(v).upper(), path)
            elif k == "color_mode":
                put(k, mode(v), path)
            elif k == "compression":
                put(k, compression(v), path)
            elif k in ("no_type3", "vector", "transparent_background", "transparency", "allow_transparency",
                       "flatten_transparency", "fonts_embedded", "readable"):
                put(k, flag(v), path)
            elif k == "font_type":
                t = key(v).replace("_", "")
                put(k, {"truetype": 42, "type42": 42, "type3": 3, "cidfonttype2": 42}.get(t, v), path)
            elif k in ("file_name", "required_text", "font_family", "background"):
                put(k, v, path)
            else:
                put(k, num(v), path)

    walk(raw)
    name = spec.get("file_name")
    if not isinstance(name, str) or not name.strip() or any(c in name for c in "/\\:\0"):
        raise ValueError("file_name must be a simple filename inside the output directory")
    fmt = Path(name).suffix.lstrip(".").upper()
    fmt = "TIFF" if fmt == "TIF" else fmt
    if spec.setdefault("format", fmt) != fmt or fmt not in ("TIFF", "PDF", "EPS"):
        raise ValueError("file_name and format must agree (TIFF, PDF or EPS)")
    for k in ("width_mm", "height_mm", "width_px", "height_px", "dpi"):
        if spec.get(k, 1) <= 0:
            raise ValueError(f"{k} must be positive")
    if "font_type" in spec:
        spec["font_type"] = int(spec["font_type"])
    return spec, unknown, origins
