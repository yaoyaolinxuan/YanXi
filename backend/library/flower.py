"""Render an editable, data-driven radial bar chart from user-provided CSV."""
import csv
import io
import math
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote

from .materials import Problem


def invalid(message):
    raise Problem(422, "invalid_chart", message)


def read_scores(raw):
    if not isinstance(raw, str) or not raw.strip():
        invalid("请粘贴含 dataset、variant、score 三列的 CSV。")
    groups, variants = {}, []
    reader = csv.reader(io.StringIO(raw.lstrip("\ufeff")), strict=True)
    try:
        header = [name.strip().lower() for name in next(reader, [])]
        if sorted(header) != ["dataset", "score", "variant"]:
            invalid("表头应包含 dataset、variant、score 三列，各出现一次。")
        for cells in reader:
            if not any(value.strip() for value in cells):
                continue
            if len(cells) != len(header):
                invalid(f"第 {reader.line_num} 行的列数不正确。")
            row = dict(zip(header, (value.strip() for value in cells)))
            group, series, value = row["dataset"], row["variant"], row["score"]
            if not group or not series or max(len(group), len(series), len(value)) > 80:
                invalid(f"请检查第 {reader.line_num} 行的名称或数值长度。")
            try:
                number = float(value)
            except ValueError:
                invalid(f"第 {reader.line_num} 行的 score 应为有限数值。")
            if not math.isfinite(number):
                invalid(f"第 {reader.line_num} 行的 score 应为有限数值。")
            scores = groups.setdefault(group, {})
            if series in scores:
                invalid(f"第 {reader.line_num} 行的组和系列组合重复。")
            scores[series] = (number, value)
            if series not in variants:
                variants.append(series)
            if len(groups) > 12 or len(variants) > 8 or len(groups) * len(variants) > 64:
                invalid("此版式支持最多 12 个组别、8 个系列，共 64 个柱位。")
    except csv.Error:
        invalid("CSV 的引号或分隔符格式有误。")
    if not groups:
        invalid("请至少输入一行数据。")
    return groups, variants


def node(parent, tag, attrs, text=None):
    el = ET.SubElement(parent, tag, {k: str(v) for k, v in attrs.items()})
    el.text = text
    return el


def point(radius, angle):
    radians = math.radians(angle)
    return f"{360+radius*math.cos(radians):.3f},{350+radius*math.sin(radians):.3f}"


def arc(radius, start, end):
    return f"M {point(radius,start)} A {radius},{radius} 0 {int(end-start>180)} 1 {point(radius,end)}"


def sector(inner, outer, start, end):
    flag = int(end-start > 180)
    return (f"M {point(inner,start)} L {point(outer,start)} A {outer},{outer} 0 {flag} 1 {point(outer,end)} "
            f"L {point(inner,end)} A {inner},{inner} 0 {flag} 0 {point(inner,start)} Z")


def shorten(s, limit):
    return s if len(s) <= limit else s[:limit-1] + "…"


def editable(parent, tag, attrs, key, kind, label, text=None):
    # Keys follow the dataset and series names across CSV edits, including names containing slashes.
    attrs.update({"data-edit-id": "/".join(quote(part, safe="") for part in key),
                  "data-edit-kind": kind, "data-edit-label": label})
    return node(parent, tag, attrs, text)


def render_flower(data):
    groups, variants = read_scores(data.get("csv"))
    title = data.get("title", "分组比较")
    palette = ["#6956bf", "#b3c2dc", "#efc9b4", "#c7dfc9", "#dcb6a8"]
    accent = data.get("color", palette[0])
    direction = data.get("direction", "lower")
    if not isinstance(title, str) or len(title) > 100:
        invalid("图题最多 100 字。")
    if direction not in ("higher", "lower"):
        invalid("请选择有效的比较方向。")
    if not isinstance(accent, str) or not re.fullmatch(r"#[0-9a-fA-F]{6}", accent):
        invalid("请选择有效的系列颜色。")
    if any(ord(c) < 32 and c not in "\t\n\r" for c in title + "".join(groups) + "".join(variants)):
        invalid("标签或图题包含无法绘制的控制字符。")
    palette[0] = accent
    palette.extend(["#a5c9cf", "#e8cd91", "#bbaac7"])
    root = ET.Element("svg", {"xmlns":"http://www.w3.org/2000/svg", "viewBox":"0 0 720 720",
                              "data-layout":"data", "width":"720", "height":"720", "role":"img", "font-family":"Georgia, SimSun, serif"})
    node(root, "title", {}, title)
    direction_label = "数值越小，柱越高" if direction == "lower" else "数值越大，柱越高"
    node(root, "desc", {}, "按组别分组的径向柱图；组内排名，" + direction_label)
    node(root, "rect", {"width":720,"height":720,"fill":"#ffffff"})
    editable(root, "text", {"x":360,"y":34,"text-anchor":"middle","font-size":23,"fill":"#263d32"},
             ("title",), "text", "图题", title)
    span = 360 / len(groups)
    gap = min(6, span*0.08)
    step = (span-gap) / len(variants)
    for index, (group, values) in enumerate(groups.items()):
        start = -90 + index*span + gap/2
        mid = start+(span-gap)/2
        group_el = editable(root, "g", {"data-group":group}, ("group", group), "group", group + " · 整组")
        curve = arc(170,start,start+span-gap)
        editable(group_el, "path", {"d":curve, "stroke":"#37483d","stroke-width":2,"fill":"none"},
                 ("arc", group), "shape", group + " · 弧线")
        gx, gy = point(151, mid).split(",")
        rotation = (mid+90 if math.sin(math.radians(mid)) <= 0 else mid-90)
        label = editable(group_el,"text",{"x":gx,"y":gy,"transform":f"rotate({rotation} {gx} {gy})",
                                          "text-anchor":"middle","dominant-baseline":"central",
                                          "font-size":16,
                                          "font-weight":"normal","fill":"#202620"},
                         ("dataset-label", group), "text", group + " · 组名", shorten(group,14))
        node(label, "title", {}, group)
        ordered = sorted({num for num, _ in values.values()}, reverse=(direction=="higher"))
        for j, series in enumerate(variants):
            if series not in values:
                continue
            number, raw = values[series]
            rank = ordered.index(number)
            length = 127 - 77*rank/max(1,len(ordered)-1)
            angle = start + step*(j+0.5)
            half = min(step*0.45,14)
            identity = group + " · " + series
            mark = editable(group_el, "g", {"data-series":series,"data-score":raw,"data-length":length},
                            ("bar",group,series), "group", identity + " · 柱和数值")
            node(mark, "title", {}, f"{identity}: {raw}")
            path = sector(176,176+length,angle-half,angle+half)
            editable(mark, "path", {"d":path, "fill":palette[j]}, ("shape",group,series), "shape", identity + " · 柱形")
            x,y = point(176+length/2,angle).split(",")
            turn = (angle+180 if math.cos(math.radians(angle)) < 0 else angle)
            rgb = [int(palette[j][k:k+2],16) for k in (1,3,5)]
            ink = "#ffffff" if sum(c*w for c,w in zip(rgb,(.299,.587,.114)))<142 else "#27342d"
            size = min(16,max(9,length/max(1,len(raw))*1.6))
            editable(mark, "text", {"x":x,"y":y,"transform":f"rotate({turn} {x} {y})","fill":ink,
                                     "font-size":size,"font-weight":"normal",
                                     "text-anchor":"middle","dominant-baseline":"central"},
                     ("value",group,series,raw), "text", identity + " · 数值", shorten(raw,13))
    legend = editable(root, "g", {}, ("legend",), "group", "整块图例")
    for j, name in enumerate(variants):
        y = 350 + (23)*(j-(len(variants)-1)/2)
        row = editable(legend, "g", {}, ("legend-row",name), "group", name + " · 图例行")
        editable(row,"rect",{"x":278,"y":y-6,"width":20,
                             "height":12,"rx":1,"fill":palette[j]},
                 ("swatch",name), "shape", name + " · 图例色块")
        ink = "#202620"
        label = editable(row,"text",{"x":306,"y":y+6,"font-size":15,
                                     "font-weight":"normal","fill":ink}, ("legend-label",name),
                         "text", name + " · 图例文字", shorten(name,14))
        node(label,"title",{},name)
    note = "柱长按组内名次排列 · "+direction_label
    editable(root,"text",{"x":360,"y":683,"text-anchor":"middle","font-size":15,"fill":"#57685c"},
             ("caption",), "text", "图注", note)
    return ET.tostring(root, encoding="unicode")
