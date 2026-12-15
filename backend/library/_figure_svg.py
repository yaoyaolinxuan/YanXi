"""Keep native SVG artwork inside a PDF selection and annotate editable objects."""

import math
import re
from base64 import b64encode
from copy import deepcopy
from xml.etree import ElementTree as ET

import fitz


SVG = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"
XML_SPACE = "{http://www.w3.org/XML/1998/namespace}space"
ET.register_namespace("", SVG)
ET.register_namespace("xlink", XLINK)

_TAGS = set("svg g defs clipPath mask use path text tspan image rect line circle ellipse polygon "
            "polyline linearGradient radialGradient stop pattern".split())
_SHAPES = set("path rect line circle ellipse polygon polyline".split())
_NUMERIC = set("viewBox width height x y x1 y1 x2 y2 cx cy fx fy r rx ry stroke-width stroke-miterlimit "
               "stroke-dasharray stroke-dashoffset opacity fill-opacity stroke-opacity font-size "
               "offset stop-opacity textLength rotate dx dy points".split())
_PAINT = {"fill", "stroke", "stop-color"}
_ENUMS = {"stroke-linecap", "stroke-linejoin", "fill-rule", "clip-rule", "font-style", "font-weight",
          "clipPathUnits", "maskUnits", "maskContentUnits", "mask-type", "gradientUnits", "spreadMethod",
          "text-anchor", "dominant-baseline", "preserveAspectRatio", "lengthAdjust", "patternUnits",
          "patternContentUnits"}
_TRANSFORMS = {"transform", "gradientTransform", "patternTransform"}
_REFS = {"clip-path", "mask"}
_HREF = {"href", f"{{{XLINK}}}href"}
_ID = r"[a-zA-Z_][a-zA-Z0-9_.-]*"
_NUMBER = r"[-+]?(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?"
_NUMBERS = re.compile(_NUMBER)
_NUMERIC_LIST = re.compile(r"[-+0-9eE.,\s%]*")
_MATRIX = re.compile(r"(matrix|translate|scale|rotate|skewX|skewY)\s*\(([-+0-9.eE,\s]+)\)")
_PAINT_VALUE = re.compile(r"(?:#[\da-fA-F]{3,8}|none|white|black|transparent|currentColor)")
_URL = re.compile(r"url\(#(" + _ID + r")\)")
_DATA_IMAGE = re.compile(r"data:image/(?:png|jpeg);base64,[A-Za-z0-9+/=\r\n]+")
_PATH = re.compile(_NUMBER + r"|[MLHVCSQTAZmlhvcsqtaz]")
_PATH_VALUE = re.compile(r"[-+0-9.eEMLHVCSQTAZmlhvcsqtaz,\s]*")
_INVALID_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")


def _tag(name):
    return f"{{{SVG}}}{name}"


def _local(node):
    return node.tag.rsplit("}", 1)[-1]


def _attr(key, value, tag):
    if key in _PAINT:
        return bool(_PAINT_VALUE.fullmatch(value) or _URL.fullmatch(value))
    if key in _REFS:
        return bool(_URL.fullmatch(value))
    if key in _HREF:
        if tag == "image":
            return bool(_DATA_IMAGE.fullmatch(value))
        return tag in ("use", "linearGradient", "radialGradient", "pattern") and bool(re.fullmatch("#" + _ID, value))
    if key in _NUMERIC:
        return bool(_NUMERIC_LIST.fullmatch(value)) or (key == "stroke-dasharray" and value == "none")
    if key in _ENUMS:
        return bool(re.fullmatch(r"[a-zA-Z0-9 _-]+", value))
    if key in _TRANSFORMS:
        return bool(_MATRIX.fullmatch(value.strip()))
    if key == "id":
        return bool(re.fullmatch(_ID, value))
    if key == "d":
        return bool(_PATH_VALUE.fullmatch(value))
    if key == "font-family":
        return bool(re.fullmatch(r"[\w. ,'()-]{1,160}", value))
    if key == XML_SPACE:
        return value in ("default", "preserve")
    return key == "style" and value.strip() in ("mask-type:alpha", "mask-type:luminance")


def _sanitize(node):
    name = _local(node)
    if name not in _TAGS or node.tag != _tag(name):
        return None
    attrs = {}
    for key, value in node.attrib.items():
        if key in _HREF and name == "image":
            value = "".join(value.split())
        if _attr(key, value, name):
            attrs[key] = value
    if "style" in attrs:
        attrs["mask-type"] = attrs.pop("style").split(":", 1)[1]
    clean = ET.Element(node.tag, attrs)
    if name in ("text", "tspan"):
        clean.text = node.text
    for child in node:
        safe = _sanitize(child)
        if safe is not None:
            previous = clean[-1] if len(clean) else None
            if (previous is not None and safe.tag == previous.tag == _tag("path")
                    and safe.get("d") == previous.get("d") and safe.get("transform") == previous.get("transform")
                    and previous.get("fill") not in (None, "none") and "stroke" not in previous.attrib
                    and safe.get("fill") == "none" and "stroke" in safe.attrib):
                previous.attrib.update({key: value for key, value in safe.attrib.items() if key.startswith("stroke")})
            else:
                clean.append(safe)
    return clean


def _floats(string):
    return [number for token in _NUMBERS.findall(string) if math.isfinite(number := float(token))]


def _matrix(string):
    match = _MATRIX.fullmatch(string.strip())
    if not match:
        return fitz.Identity
    name, coordinates = match.groups()
    values = _floats(coordinates)
    if name == "matrix" and len(values) == 6:
        return fitz.Matrix(*values)
    if name == "translate" and len(values) in (1, 2):
        return fitz.Matrix(1, 0, 0, 1, values[0], values[1] if len(values) == 2 else 0)
    if name == "scale" and len(values) in (1, 2):
        return fitz.Matrix(values[0], values[-1])
    if name == "rotate" and len(values) == 1:
        return fitz.Matrix(values[0])
    return fitz.Identity


def _path_points(string):
    # MuPDF emits absolute SVG paths with collapsed command letters and cubic curves.
    parts = _PATH.findall(string)
    current = start = (0, 0)
    index, command = 0, ""
    lengths = {"M": 2, "L": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "T": 2, "A": 7}
    while index < len(parts):
        if parts[index].isalpha():
            command = parts[index]
            index += 1
        kind = command.upper()
        if kind == "Z":
            current = start
            command = ""
            continue
        size = lengths.get(kind, 0)
        values = parts[index:index + size]
        if not size or len(values) < size or any(value.isalpha() for value in values):
            break
        index += size
        coords = [float(value) for value in values]
        x, y = current if command.islower() else (0, 0)
        if kind == "H":
            points = [(x + coords[0], current[1])]
        elif kind == "V":
            points = [(current[0], y + coords[0])]
        elif kind == "A":
            points = [(current[0] - abs(coords[0]), current[1] - abs(coords[1])),
                      (current[0] + abs(coords[0]), current[1] + abs(coords[1])),
                      (x + coords[-2], y + coords[-1])]
        else:
            points = [(x + px, y + py) for px, py in zip(coords[::2], coords[1::2])]
        current = points[-1]
        if kind == "M":
            start, command = current, "l" if command.islower() else "L"
        yield from points


def _first(node, attr, fallback=0):
    values = _floats(node.get(attr, ""))
    return values[0] if values else fallback


def _extent(points, transform):
    projected = [fitz.Point(x, y) * transform for x, y in points if math.isfinite(x) and math.isfinite(y)]
    if not projected:
        return None
    return fitz.Rect(min(point.x for point in projected) - 0.3, min(point.y for point in projected) - 0.3,
                     max(point.x for point in projected) + 0.3, max(point.y for point in projected) + 0.3)


def _leaf_box(node, matrix):
    name = _local(node)
    if name == "path":
        return _extent(_path_points(node.get("d", "")), matrix)
    if name in ("polygon", "polyline"):
        points = _floats(node.get("points", ""))
        return _extent(zip(points[::2], points[1::2]), matrix)
    if name in ("circle", "ellipse"):
        x, y = _first(node, "cx"), _first(node, "cy")
        rx, ry = _first(node, "rx", _first(node, "r")), _first(node, "ry", _first(node, "r"))
        return fitz.Rect(x - rx, y - ry, x + rx, y + ry) * matrix
    if name == "line":
        return _extent([(_first(node, "x1"), _first(node, "y1")),
                        (_first(node, "x2"), _first(node, "y2"))], matrix)
    x, y = _first(node, "x"), _first(node, "y")
    if name == "text":
        positions = _floats(node.get("x", "")) or [x]
        baselines = _floats(node.get("y", "")) or [y]
        size = abs(_first(node, "font-size", 10))
        extra = size * (0.85 if len(positions) > 1 else max(1, len(node.text or "")) * 0.55)
        return fitz.Rect(min(positions), min(baselines) - size,
                         max(positions) + extra, max(baselines) + size * 0.27) * matrix
    return fitz.Rect(x, y, x + _first(node, "width"), y + _first(node, "height")) * matrix


def _plain_text(node):
    """Flatten each positioned text span while retaining its glyph positions."""
    if node.text and node.text.strip():
        leaf = ET.Element(node.tag, node.attrib)
        leaf.text = node.text
        yield leaf
    for child in node:
        if _local(child) == "tspan" and child.text and child.text.strip():
            leaf = ET.Element(node.tag, {**node.attrib, **child.attrib})
            leaf.text = child.text
            yield leaf


def _href(node):
    return node.get(f"{{{XLINK}}}href", node.get("href", ""))


def _visible_boxes(node, matrix, definitions, visited):
    if node is None:
        return
    name = _local(node)
    matrix = _matrix(node.get("transform", "")) * matrix
    if name in _SHAPES | {"image", "text"}:
        yield _leaf_box(node, matrix)
    elif name == "use":
        target = _href(node)[1:]
        if target not in visited:
            shift = fitz.Matrix(1, 0, 0, 1, _first(node, "x"), _first(node, "y"))
            yield from _visible_boxes(definitions.get(target), shift * matrix, definitions, visited | {target})
    else:
        for child in node:
            yield from _visible_boxes(child, matrix, definitions, visited)


def _references(node):
    for child in node.iter():
        for attr, value in list(child.attrib.items()):
            if attr in _HREF and value.startswith("#"):
                yield child, attr, value[1:], "#{}"
            elif attr in _REFS | _PAINT and (match := _URL.fullmatch(value)):
                yield child, attr, match[1], "url(#{})"


def _font_aliases(node):
    family = node.get("font-family", "")
    if family.startswith(("NimbusRom", "Times", "TeXGyreTermes")):
        node.set("font-family", "Times New Roman, serif")
    elif family.startswith(("Helvetica", "NimbusSan", "TeXGyreHeros")):
        node.set("font-family", "Arial, sans-serif")


def _svg_viewport(root, crop, figure):
    width, height = f"{crop.width:.4f}", f"{crop.height:.4f}"
    root.attrib.update(width=width, height=height, viewBox=f"{crop.x0:.4f} {crop.y0:.4f} {width} {height}")
    title = ET.SubElement(root, _tag("title"))
    title.text = f"{figure['label']} · PDF page {figure['page']}"
    if figure["caption"]:
        desc = ET.SubElement(root, _tag("desc"))
        desc.text = _INVALID_XML.sub("", figure["caption"])


def render_raster_svg(crop, figure, png):
    """Place a visible PDF crop into the SVG as a single, movable bitmap layer."""
    root = ET.Element(_tag("svg"))
    _svg_viewport(root, crop, figure)
    ET.SubElement(root, _tag("image"), {
        "x": f"{crop.x0:.4f}", "y": f"{crop.y0:.4f}", "width": root.get("width"), "height": root.get("height"),
        "preserveAspectRatio": "none", f"{{{XLINK}}}href": "data:image/png;base64," + b64encode(png).decode("ascii"),
        "data-edit-id": "image-1", "data-edit-kind": "image", "data-edit-label": "原图图层",
    })
    return ET.tostring(root, encoding="utf-8")


def render_svg(page, crop, figure):
    """Crop the rendered vector tree and trust only drawing vocabulary."""
    native = ET.fromstring(_INVALID_XML.sub("", page.get_svg_image(text_as_path=False)))
    root = _sanitize(native)
    definitions = {node.get("id"): node for node in root.iter() if node.get("id")}
    definition_owner = {part.get("id"): item for defs in root.findall(_tag("defs"))
                        for item in defs for part in item.iter() if part.get("id")}
    counts = dict(shape=0, text=0, image=0, group=0)

    def mark(node, kind, label):
        counts[kind] += 1
        node.set("data-edit-id", f"{kind}-{counts[kind]}")
        node.set("data-edit-kind", kind)
        name = {"shape": "路径", "image": "图片", "group": "图层", "text": "文字"}[kind]
        node.set("data-edit-label", label or f"{name} {counts[kind]}")

    def prune(node, matrix, window):
        name = _local(node)
        transform = _matrix(node.get("transform", "")) * matrix
        if match := _URL.fullmatch(node.get("clip-path", "")):
            clipping = definitions.get(match[1])
            if clipping is not None and clipping.get("clipPathUnits") != "objectBoundingBox":
                clippings = [box for box in _visible_boxes(clipping, transform, definitions, set()) if box]
                if clippings:
                    clip_region = clippings[0]
                    for box in clippings[1:]:
                        clip_region |= box
                    window = window & clip_region
        if window.is_empty:
            return []
        if name == "g":
            children = [leaf for child in node for leaf in prune(child, transform, window)]
            if not children:
                return []
            node[:] = children
            if len(children) >= 2 and any(child.get("data-edit-id") for child in children):
                mark(node, "group", "")
            return [node]
        if name == "text":
            leaves = [leaf for leaf in _plain_text(node) if _leaf_box(leaf, transform).intersects(window)]
            for leaf in leaves:
                mark(leaf, "text", leaf.text.strip()[:80])
                _font_aliases(leaf)
            return leaves
        if name not in _SHAPES | {"image", "use"} or (name in {"image", "use"} and not _href(node)):
            return []
        if not any(box and box.intersects(window) for box in _visible_boxes(node, matrix, definitions, set())):
            return []
        kind = "shape"
        if name == "image" and _href(node):
            kind = "image"
        elif name == "use":
            target = definitions.get(_href(node)[1:])
            if target is not None and _local(target) == "image":
                kind = "image"
        mark(node, kind, "")
        return [node]

    art = [leaf for child in root if _local(child) != "defs" for leaf in prune(child, fitz.Identity, crop)]
    root[:] = []
    _svg_viewport(root, crop, figure)
    root.extend(art)

    # Suppress unused definitions and ensure references remain local when embedded in an editor.
    needed = {key for _, _, key, _ in _references(root)}
    added = {node.get("id") for node in root.iter() if node.get("id")}
    defs = ET.Element(_tag("defs"))
    while needed:
        key = min(needed)
        needed.remove(key)
        definition = definition_owner.get(key, definitions.get(key))
        if key in added or definition is None:
            continue
        added.update(node.get("id") for node in definition.iter() if node.get("id"))
        defs.append(deepcopy(definition))
        needed.update(target for _, _, target, _ in _references(definition) if target not in added)
    if len(defs):
        root.insert(0, defs)
    prefix = figure["id"] + "-"
    for node, attr, key, pattern in _references(root):
        if key in added:
            node.set(attr, pattern.format(prefix + key))
        else:
            node.attrib.pop(attr, None)
    for node in root.iter():
        if key := node.get("id"):
            node.set("id", prefix + key)
    return ET.tostring(root, encoding="utf-8"), counts
