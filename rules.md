# 配置与判据

## 输入示例

下面是说明用的最小示例，可配合同目录中自备的作图脚本运行。正式运行时使用案例实际提供的文件。

```json
{
  "file_name": "Fig1.tif",
  "format": "TIFF",
  "width_mm": 85,
  "height_mm": 63,
  "dpi": 600,
  "color_mode": "RGB",
  "compression": "LZW",
  "max_file_size_bytes": 5000000
}
```

```python
from matplotlib import pyplot as plt

def make_figure():
    fig, ax = plt.subplots()
    ax.plot([0, 1, 2], [1, 3, 2], linewidth=0.6)
    ax.set(xlabel="Time (s)", ylabel="Signal (mV)")
    return fig
```

## 可直接使用的字段

| 含义 | 规范键与判断方式 |
|---|---|
| 文件 | 必填 `file_name` 为单个文件名。支持 .tif、.tiff、.pdf、.eps，`format` 如提供须匹配。单页。 |
| 尺寸 | `width_mm`、`height_mm` 支持改用后缀 `_cm`、`_in`、`_pt`。也可用 `size_mm: [宽, 高]`。单边缺省时按原图比例推算，双边缺省时沿用原尺寸。TIFF 可给 `width_px`、`height_px`。 |
| 分辨率 | TIFF 的 `dpi` 为两轴目标，`min_dpi` 为下限。无要求时按 300 dpi 出图，有更高下限时取更高值。PDF、EPS 的 `dpi` 仅用于栅格层，默认按放置后的两轴最低值检查。`min_image_dpi` 约束嵌图，若要求原始数组采样，需另核源数组。 |
| 容差 | 优先使用 `tolerance_mm`、`dpi_tolerance`。缺省时 TIFF 考虑半个像素的取整误差，矢量边长允许 0.001 mm，分辨率允许 0.01 dpi。项目另有要求则按项目调整。 |
| 颜色与位深 | TIFF 支持 `color_mode` 为 RGB、RGBA、L、LA、CMYK、1。灰度名 Gray 或 Grayscale 归为 L。`bit_depth` 指每通道位数。默认 8 位，二值模式为 1 位。未提供印刷配置时仅作通用色彩转换。带指定 ICC、专色或 16 位保真要求需另外实现。 |
| 压缩与体积 | TIFF 的 `compression` 支持 LZW、Deflate/ZIP、PackBits、raw 等，受本机编码器限制。缺省用 LZW。`max_bytes`、`max_kb`、`max_mb` 或 `max_file_size_bytes` 等表示上限。缺省 KB、MB 按十进制，若按 KiB、MiB 计量需先换算为字节。 |
| 矢量和文字 | `vector: true` 要求有矢量图元。`max_images: 0` 排除嵌图。`fonts_embedded`、`no_type3`、`font_type`（3 或 42）、`font_family`、`min_font_size_pt`、`min_linewidth_pt` 分项核验。42 在 PDF 中对应 TrueType 或 CIDFontType2。默认嵌入 TrueType。`required_text` 是字符串或列表，忽略空白比对抽出的文字。 |
| 透明度 | `background` 为背景色，`transparent_background` 指四角透明，`transparency` 布尔值指存在透明属性。TIFF 检查 A 通道并另记实际范围。PDF 检查使用的图形状态与遮罩。`allow_transparency: true` 表示许可，`false` 表示禁止。`flatten_transparency: true` 要求消除透明，EPS 始终作不透明处理。 |
| 边缘 | `margin_mm` 指成品可见墨迹与最近纸边距离的下限。缺省检查是否触边。全出血构图应依据原要求判断。 |

配置支持常见别名及部分分组，详见 `scripts/spec.py`。例如 `size_mm` 可为含 `width`、`height` 的对象，`fonts` 可含 `embed` 和 `type`。数值单位以键名为准。多种指标冲突时回查原文。未知技术字段会以 `unmapped.` 开头列为失败项。

## 如何判读

- TIFF 先按目标尺寸乘每英寸采样数，并取最近的整数像素，再让 Agg 直接绘制。文件重新解码后读标签 282、283、296、259、258，用像素数除以各方向实际 dpi 再乘 25.4。仅凭光栅文件无法还原矢量描边、字体或可检索文字。
- 对 TIFF 的最小线宽要求，脚本用原场景辅助估计。独立重绘须与文件解码像素完全一致，再从细到粗逐组加宽 1 像素，最多试 12 组。首个导致像素变化的描边组给出可见线宽的估计值。`stroke_replay` 记录各次通道差异。基准不一致、特殊网格边缘、填充纹理或无可验证变化时，不能判定通过。若任务要求脱离源场景独立测量，另作像素剖面检查，不能把该估计称为固有线宽。
- PDF 从 MediaBox 和 UserUnit 换算物理尺寸，遍历内容流、Form、字体程序及绘制变换。EPS 优先使用 HiResBoundingBox，并保留整数 BoundingBox，解析 Matplotlib 原生 PostScript 的绘制命令、字体资源和图片尺寸。没有整页 DPI 的纯矢量页，其嵌图分辨率检查标记为不适用。嵌入图像同时记录放置尺寸推得的有效 DPI 与可获得的源数组采样信息。检查源科学图像的原生细节时还须回到原始材料。
- 对半透明普通图元，可按面板底色预混以保留路径。矩形坐标内的普通单色误差带还会按带形裁剪并重绘下方网格。比较预混前后 Agg 图，任一 RGB 通道变化超过 16 级的像素占比超过 0.1% 时提示复核并标为失败。复杂相互遮挡、透明渐变与栅格层交叠时需对照渲染。必要时只合成受影响的局部层，并复核矢量和嵌图限制。EPS 静态解析仅面向 Matplotlib 原生输出，PDF 特殊色彩空间、非标准字体、重编码或内联图像可能需要专门检查。
- 页面预览与导出前 Agg 参考图在同一网格比较墨迹，最长边至多 1400 像素，允许 3 个网格像素位置差。正反覆盖率均不低于 85%，长宽比相对误差小于 1.5% 才通过这一辅助检查。浅色、深色背景、满版图片或刻意出血可能影响判断。它不能证明文字逐字正确或无局部重叠。
