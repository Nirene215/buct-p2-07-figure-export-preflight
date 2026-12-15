#!/usr/bin/env python3
"""Run as export_artwork.py requirements.json plot.py output_directory."""
import argparse
import hashlib
import json
import logging
import re
import sys
import tempfile
import warnings
from pathlib import Path

sys.dont_write_bytecode = True

from scripts.spec import parse


class GlyphLog(logging.Handler):
    def __init__(self):
        super().__init__(logging.WARNING)
        self.messages = []

    def emit(self, record):
        if re.search("glyph|dummy symbol", record.getMessage(), re.I):
            self.messages.append(record.getMessage())


def generate(cfg, plot, path, notes):
    import matplotlib as mpl
    mpl.use("Agg", force=True)
    from matplotlib.lines import Line2D
    from scripts import drawing, media

    fig = drawing.load_plot(plot)
    ft = cfg.get("font_type", 42)
    if ft not in (3, 42):
        raise ValueError("Supported Matplotlib font types are 3 and 42")
    mpl.rcParams.update({"savefig.bbox": None, "savefig.transparent": False,
                         "pdf.fonttype": ft, "pdf.use14corefonts": False, "pdf.compression": 9,
                         "ps.fonttype": ft, "ps.useafm": False, "ps.usedistiller": None})
    dpi = drawing.canvas_size(fig, cfg)
    drawing.style(fig, cfg, notes)
    alpha, bg = drawing.background(fig, cfg)
    glyphs = GlyphLog()
    log = logging.getLogger("matplotlib")
    log.addHandler(glyphs)
    try:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            source = drawing.fit(fig, cfg)
            source["axes_images"] = drawing.source_images(fig)
            source["has_lines"] = any(isinstance(a, Line2D) and a.get_visible() and
                                      not a.get_rasterized() and a.get_linewidth() > 0 and
                                      a.get_linestyle() not in ("None", "", " ") and len(a.get_xdata()) >= 2
                                      for ax in fig.axes if ax.get_visible() for a in ax.lines)
            ref = drawing.reference(fig)
            if cfg["format"] == "EPS" or (cfg["format"] == "PDF" and (
                    cfg.get("flatten_transparency") or not cfg.get("allow_transparency", True)
                    or cfg.get("transparency") is False)):
                if drawing.flatten(fig, bg, notes):
                    import numpy as np
                    before = np.asarray(ref.convert("RGB"), dtype="int16")
                    after = np.asarray(drawing.reference(fig).convert("RGB"), dtype="int16")
                    delta = np.max(np.abs(before-after), axis=2)
                    source["flatten_changed_fraction"] = float((delta > 16).mean())
                    source["flatten_max_delta"] = int(delta.max())
            media.export(fig, ref, path, cfg, dpi, alpha, bg, notes)
        for msg in sorted({str(w.message) for w in caught}):
            if re.search("glyph|dummy symbol", msg, re.I):
                glyphs.messages.append(msg)
            else:
                notes.append(msg)
        source["glyph_warnings"] = sorted(set(glyphs.messages))
    finally:
        log.removeHandler(glyphs)
    if source["axes_images"]:
        notes.append("Source array sampling is recorded separately. Placed-image or output DPI does not prove native detail.")
    data, im = media.inspect(path, cfg["format"], round(fig.dpi))
    data.update(file_name=path.name, file_size_bytes=path.stat().st_size, sha256=digest(path))
    if im:
        media.visual(im, ref, data, cfg)
        if data["format"] == "TIFF" and "min_linewidth_pt" in cfg:
            notes.append("TIFF stroke width is a scene-assisted estimate verified by decoded pixel differences, not a TIFF attribute.")
            try:
                data["min_linewidth_pt"], data["stroke_replay"] = media.raster_width(fig, im, bg)
            except Exception as e:
                notes.append(f"TIFF stroke replay unavailable: {e}")
    else:
        notes.append(data["render_error"])
    return data, source


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dump(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False)+"\n", encoding="utf-8")


def execute(req, plot, out):
    from scripts.report import compare
    req, plot, out = [Path(s).resolve() for s in (req, plot, out)]
    out.mkdir(parents=True, exist_ok=True)
    for fname in ("result.json", "preflight.json"):
        if (out/fname).resolve() in (req, plot):
            raise ValueError("Use an output directory separate from the input files")
    notes = []
    report = {"checks": {}, "all_pass": False, "notes": notes}
    result = {"status": "failed", "artifacts": [], "preflight": "preflight.json",
              "sources": [req.name, plot.name]}
    with tempfile.TemporaryDirectory(dir=out) as scratch:
        tmp = Path(scratch)
        try:
            raw = json.loads(req.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict) and "case_id" in raw:
                result["case_id"] = raw["case_id"]
            cfg, extra, fields = parse(raw)
            report["requirement_paths"] = fields
            target = tmp / cfg["file_name"]
            data, source = generate(cfg, plot, target, notes)
            checks = compare(cfg, extra, data, source, notes)
            target.replace(out/target.name)
            report.update(file_name=target.name, measurements=data, source_diagnostics=source,
                          checks=checks, all_pass=all(v["pass"] for v in checks.values()))
            result.update(status="success" if report["all_pass"] else "partial",
                          file_name=target.name, artifacts=[target.name, "preflight.json"])
        except Exception as e:
            report["error"] = f"{type(e).__name__}: {e}"
            report["checks"]["export_and_inspect"] = {"required": True, "measured": None, "pass": False}
            result.update(error=report["error"], artifacts=["preflight.json"])
            print(report["error"], file=sys.stderr)
        result["all_pass"] = report["all_pass"]
        result["failed_checks"] = [k for k, v in report["checks"].items() if not v["pass"]]
        for name, obj in (("preflight.json", report), ("result.json", result)):
            dump(tmp/name, obj)
            (tmp/name).replace(out/name)
    print(json.dumps(result, ensure_ascii=True))
    return {"success": 0, "partial": 1, "failed": 2}[result["status"]]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("requirements")
    parser.add_argument("plot")
    parser.add_argument("output")
    args = parser.parse_args()
    sys.exit(execute(args.requirements, args.plot, args.output))
