"""Prepare a fixed canvas, retaining the supplied plot and its data coordinates."""
import copy
import importlib.util
import math
import os
import sys
from functools import lru_cache

import matplotlib as mpl
import numpy as np
from matplotlib import font_manager as fm
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.collections import Collection, PolyCollection
from matplotlib.colors import to_hex, to_rgba
from matplotlib.figure import Figure
from matplotlib.image import AxesImage
from matplotlib.legend import Legend
from matplotlib.lines import Line2D
from matplotlib.patches import Patch
from matplotlib.path import Path
from matplotlib.text import Text
from matplotlib.transforms import Bbox
from PIL import Image


def load_plot(path):
    # Scripts may import a sibling module or open a local data file.
    here = os.getcwd()
    sys.path.insert(0, str(path.parent))
    try:
        os.chdir(path.parent)
        spec = importlib.util.spec_from_file_location("_supplied_plot", path)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mod
        spec.loader.exec_module(mod)
        fig = mod.make_figure()
        if not isinstance(fig, Figure):
            raise TypeError("make_figure() must return one matplotlib.figure.Figure")
        return fig
    finally:
        os.chdir(here)
        sys.path.remove(str(path.parent))


def canvas_size(fig, cfg):
    fmt = cfg["format"]
    dpi = cfg.get("dpi", max(300, cfg.get("min_dpi", 0), cfg.get("min_image_dpi", 0)))
    w, h = fig.get_size_inches()
    x = cfg["width_mm"]/25.4 if "width_mm" in cfg else cfg.get("width_px", 0)/dpi
    y = cfg["height_mm"]/25.4 if "height_mm" in cfg else cfg.get("height_px", 0)/dpi
    x, y = x or (w*y/h if y else w), y or (h*x/w if x else h)
    if fmt == "TIFF":
        # Agg truncates fractional pixel dimensions. Select the nearest integer
        # before rendering. No resize is applied to the resulting image.
        x, y = [(math.floor(d*dpi+0.5)+1e-7)/dpi for d in (x, y)]
    if min(x*dpi, y*dpi) < 1:
        raise ValueError("Page would have a zero pixel dimension")
    fig.set_size_inches(x, y, forward=False)
    fig.set_dpi(dpi if fmt == "TIFF" else min(180, max(96, dpi)))
    FigureCanvasAgg(fig)
    return dpi


@lru_cache(maxsize=96)
def charmap(path):
    try:
        return frozenset(fm.get_font(path).get_charmap())
    except Exception:
        return frozenset()


def style(fig, cfg, notes):
    """Do not add edges to borderless objects or turn hidden lines into data."""
    min_width = cfg.get("min_linewidth_pt", 0)
    min_size = cfg.get("min_font_size_pt", 0)
    marker_width = math.ceil(min_width*10)/10 if cfg["format"] == "EPS" else min_width
    # Resolve tick strings before selecting fonts, without caching a failed
    # MathText render of a mixed-script title.
    for ax in fig.axes:
        for axis in (ax.xaxis, ax.yaxis):
            axis._update_ticks()
    repaired = set()
    families = cfg.get("font_family")
    if isinstance(families, str):
        families = [families]
    for a in fig.findobj():
        if cfg.get("max_images") == 0 and cfg["format"] != "TIFF":
            if a.get_rasterized():
                a.set_rasterized(False)
            if a in fig.axes:
                a.set_rasterization_zorder(None)
        if isinstance(a, Text):
            if a.get_fontsize() < min_size:
                a.set_fontsize(min_size)
            if families:
                a.set_fontfamily(families)
            chars = {ord(c) for c in a.get_text() if ord(c) > 126}
            if chars and not a.get_usetex():
                primary = fm.findfont(a.get_fontproperties())
                missing = chars - charmap(primary)
                if missing:
                    candidates = sorted(fm.fontManager.ttflist, key=lambda f: (
                        not any(n in f.name for n in ("Noto Sans CJK", "Noto Sans SC", "WenQuanYi", "Microsoft YaHei", "SimHei")),
                        f.style != "normal", f.name))
                    for f in candidates:
                        if not missing:
                            break
                        if missing.intersection(charmap(f.fname)):
                            # MathText can choose only the primary face for the
                            # ordinary text surrounding an inline formula.
                            names = a.get_fontfamily()
                            if "$" in a.get_text() and missing <= charmap(f.fname):
                                a.set_fontfamily([f.name, *names])
                            else:
                                a.set_fontfamily([*names, f.name])
                            missing -= charmap(f.fname)
                            repaired.add(f.name)
        elif min_width and isinstance(a, (Line2D, Patch)):
            if 0 < a.get_linewidth() < min_width:
                a.set_linewidth(min_width)
            if isinstance(a, Line2D) and 0 < a.get_markeredgewidth() < marker_width:
                a.set_markeredgewidth(marker_width)
        elif min_width and isinstance(a, Collection):
            widths = np.asarray(a.get_linewidths())
            if np.any((widths > 0) & (widths < marker_width)):
                a.set_linewidths(np.where(widths > 0, np.maximum(widths, marker_width), widths))
    if repaired:
        notes.append("Added installed fallback font families: " + ", ".join(sorted(repaired)))


def visible_boxes(fig, renderer):
    # Axis tick pools include labels outside the current view interval.
    unused = set()
    for ax in fig.axes:
        for axis in (ax.xaxis, ax.yaxis):
            labels = {a for t in [*axis.majorTicks, *axis.minorTicks] for a in (t.label1, t.label2)}
            if ax.axison and axis.get_visible():
                labels.difference_update(a for t in axis._update_ticks() for a in (t.label1, t.label2))
            unused.update(labels)
    for obj in fig.findobj(match=lambda a: isinstance(a, (Text, Legend))):
        if obj in unused or not obj.get_visible() or (isinstance(obj, Text) and not obj.get_text().strip()):
            continue
        if obj.axes is not None and not obj.axes.get_visible():
            continue
        box = obj.get_window_extent(renderer)
        if box.width > 0 and box.height > 0 and np.isfinite(box.extents).all():
            yield obj, box


def fit(fig, cfg):
    """Inset overflowing axes as one group, preserving relative panel positions."""
    w, h = fig.bbox.size
    pad = (cfg.get("margin_mm", 0.85) + 0.3) * fig.dpi / 25.4
    if min(w, h) <= 2*pad:
        raise ValueError("The requested margins leave no drawable area")
    changes = 0
    for _ in range(8):
        fig.canvas.draw()
        renderer = fig.canvas.get_renderer()
        objs = list(visible_boxes(fig, renderer))
        boxes = [ax.get_tightbbox(renderer) for ax in fig.axes if ax.get_visible()]
        boxes = [b for b in boxes if b is not None and np.isfinite(b.extents).all()]
        moved = False
        for obj, b in objs:
            # Figure-level captions do not follow an axes shift.
            if obj in fig.texts:
                dx = max(0, pad-b.x0) - max(0, b.x1-w+pad)
                dy = max(0, pad-b.y0) - max(0, b.y1-h+pad)
                if max(abs(dx), abs(dy)) > 0.25:
                    tr = obj.get_transform()
                    obj.set_position(tr.inverted().transform(tr.transform(obj.get_position()) + [dx, dy]))
                    moved = True
            elif obj.axes is not None:
                boxes.append(b)
        if not boxes:
            break
        b = Bbox.union(boxes)
        left, bottom, right, top = np.maximum([pad-b.x0, pad-b.y0, b.x1-w+pad, b.y1-h+pad], 0)
        if max(left, right, bottom, top) < 0.5 and not moved:
            break
        if hasattr(fig, "set_layout_engine"):
            fig.set_layout_engine("none")
        if max(left, right, bottom, top) >= 0.5:
            positions = [(ax, ax.get_position(original=True).frozen()) for ax in fig.axes]
            whole = Bbox.union([pos for _, pos in positions])
            sx = 1 - (left+right)/(whole.width*w)
            sy = 1 - (bottom+top)/(whole.height*h)
            if min(sx, sy) < 0.1:
                break
            for ax, p in positions:
                ax.set_position([whole.x0 + left/w + (p.x0-whole.x0)*sx,
                                 whole.y0 + bottom/h + (p.y0-whole.y0)*sy,
                                 p.width*sx, p.height*sy])
        changes += 1
    fig.canvas.draw()
    boxes = list(visible_boxes(fig, fig.canvas.get_renderer()))
    outside = [getattr(obj, "get_text", lambda: "legend")() for obj, b in boxes
               if min(b.x0, b.y0, w-b.x1, h-b.y1) < -0.5]
    return {"layout_iterations": changes, "outside_canvas": outside,
            "visible_text_count": sum(isinstance(obj, Text) for obj, _ in boxes)}


def source_images(fig):
    images = []
    for a in fig.findobj(AxesImage):
        if a.get_visible():
            h, w = a.get_array().shape[:2]
            b = a.get_window_extent()
            if b.width and b.height:
                images.append({"width_px": w, "height_px": h,
                               "dpi_x": round(w*fig.dpi/abs(b.width), 3),
                               "dpi_y": round(h*fig.dpi/abs(b.height), 3)})
    return images


def background(fig, cfg):
    face = fig.get_facecolor()
    bg = cfg.get("background", to_hex(face) if face[3] == 1 else "white")
    alpha = cfg.get("transparent_background", str(bg).lower() in ("transparent", "none"))
    if cfg["format"] == "TIFF":
        alpha = cfg.get("transparency", alpha or cfg.get("color_mode") in ("RGBA", "LA"))
    if cfg.get("flatten_transparency") or not cfg.get("allow_transparency", True) or cfg["format"] == "EPS":
        alpha = False
    if str(bg).lower() in ("transparent", "none"):
        bg = "white"
    fig.patch.set_facecolor("none" if alpha else bg)
    if alpha:
        for ax in fig.axes:
            ax.patch.set_facecolor("none")
    return alpha, bg


def restore_grid(band, paint, matte):
    """Repaint only the sections of underlying gridlines inside a solid band."""
    ax = band.axes
    if (ax is None or not ax.axison or ax.name != "rectilinear" or
            not band.get_paths() or np.any(band.get_offsets()) or band.get_hatch()):
        return 0
    clip = Path.make_compound_path(*band.get_paths())
    n = 0
    for axis in (ax.xaxis, ax.yaxis):
        if not axis.get_visible() or axis.get_zorder() > band.get_zorder():
            continue
        for tick in axis._update_ticks():
            line = tick.gridline
            if not line.get_visible():
                continue
            c = to_rgba(line.get_color(), line.get_alpha())
            under = np.array(c[:3])*c[3] + matte*(1-c[3])
            over = np.array(paint[:3])*paint[3] + under*(1-paint[3])
            part = copy.copy(line)
            part.set_alpha(None)
            part.set_color(over)
            part.set_label("_nolegend_")
            part.set_clip_box(ax.bbox)
            part.set_clip_path(clip, band.get_transform())
            part.set_zorder(band.get_zorder() + 1e-7)
            part.set_in_layout(False)
            ax.add_artist(part)
            n += 1
    return n


def flatten(fig, bg, notes):
    """Preblend ordinary semi-transparent vector paints against their panel matte."""
    count = grids = 0
    for a in fig.findobj():
        if not a.get_visible():
            continue
        matte = np.array(to_rgba(bg)[:3])
        if hasattr(a.axes, "patch") and a is not a.axes.patch:
            fc = a.axes.patch.get_facecolor()
            matte = np.array(fc[:3])*fc[3] + matte*(1-fc[3])

        def mix(c, alpha=None):
            rgba = np.array(to_rgba(c, alpha))
            if 0 < rgba[3] < 1:
                rgba[:3] = rgba[:3]*rgba[3] + matte*(1-rgba[3])
                rgba[3] = 1
            return tuple(rgba)

        if isinstance(a, (Text, Line2D)):
            props = ["color"]
            if isinstance(a, Line2D) and a.get_marker() not in ("None", "", " ", None):
                props += ["markerfacecolor", "markeredgecolor"]
            values = {p: to_rgba(getattr(a, "get_"+p)(), a.get_alpha()) for p in props}
            if any(0 < c[3] < 1 for c in values.values()):
                a.set_alpha(None)
                for p, c in values.items():
                    getattr(a, "set_"+p)(mix(c))
                count += 1
        elif isinstance(a, Patch):
            fc, ec = a.get_facecolor(), a.get_edgecolor()
            if any(0 < c[3] < 1 for c in (fc, ec)):
                a.set_alpha(None)
                a.set_facecolor(mix(fc))
                a.set_edgecolor(mix(ec))
                count += 1
        elif isinstance(a, Collection):
            fc, ec = a.get_facecolors().copy(), a.get_edgecolors().copy()
            if isinstance(a, PolyCollection) and len(fc) == 1 and 0 < fc[0, 3] < 1:
                grids += restore_grid(a, fc[0], matte)
            if any(np.any((c[:, 3] > 0) & (c[:, 3] < 1)) for c in (fc, ec) if len(c)):
                a.set_alpha(None)
                for setter, cols in ((a.set_facecolors, fc), (a.set_edgecolors, ec)):
                    if len(cols):
                        setter([mix(c) for c in cols])
                count += 1
        elif isinstance(a, AxesImage):
            rgba = a.to_rgba(a.get_array(), bytes=True)
            alpha = rgba[:, :, 3:4].astype(float)/255
            if a.get_alpha() is not None:
                alpha *= np.asarray(a.get_alpha())[..., None]
            if (alpha != 1).any():
                a.set_alpha(None)
                a.set_data(np.rint(rgba[:, :, :3]*alpha+255*matte*(1-alpha)).astype("uint8"))
                count += 1
    if count:
        notes.append(f"Preblended {count} artist(s) on a solid panel background. Inspect overlaps, gradients and overprinting.")
    if grids:
        notes.append(f"Repainted {grids} gridline segments clipped to translucent bands.")
    return count


def reference(fig):
    fig.canvas.draw()
    return Image.fromarray(np.asarray(fig.canvas.buffer_rgba())).copy()
