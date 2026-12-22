"""Package the real workbench UI with a read-only browser data source."""
import base64
import io
import json
from pathlib import Path
import re

ROOT = Path(__file__).parent
STATIC = ROOT.parent / "static"


def _display_copy(uri):
    """Compress presentation assets only. Scoring always uses the original crops."""
    from PIL import Image, features

    if not features.check("webp"):
        return uri
    with Image.open(io.BytesIO(base64.b64decode(uri.split(",", 1)[1]))) as image:
        output = io.BytesIO()
        image.save(output, "WEBP", quality=77, method=3)
        return "data:image/webp;base64," + base64.b64encode(output.getvalue()).decode()


def _research_bundle(samples):
    # Keep the first 30 seconds interactive while the rest of the HTML streams in.
    # The same file must also work fully offline without any fetch requests.
    data = json.loads(samples)
    later = []
    for index, track in enumerate(data["tracks"]):
        track["image"] = _display_copy(track["image"])
        figure = _display_copy(track["frame"])
        if track["start"] < 30:
            track["frame"] = figure
        else:
            track["frame"] = None
            later.append((index, figure))
    data["remaining"] = len(later)
    chunks = []
    for start in range(0, len(later), 5):
        payload = json.dumps(later[start:start + 5]).replace("<", r"\u003c")
        chunks.append("<script>window.MetaEyeDemo.figures(" + payload + ")</script>")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c"), "\n".join(chunks)


def template(epfl):
    html = (STATIC / "index.html").read_text(encoding="utf8")
    # Both outputs use the same workbench, styles, icons and script order.
    html = re.sub(r'  <(?:link rel="stylesheet"|script src=)[^\n]+\n', '', html)
    for asset in ("mark.svg", "camera-idle.svg"):
        uri = "data:image/svg+xml;base64," + base64.b64encode((STATIC / asset).read_bytes()).decode()
        html = html.replace("/static/" + asset, uri)
    css = "\n".join((STATIC / (name + ".css")).read_text(encoding="utf8")
                    for name in ("tokens", "base", "app", "team", "trajectory", "workspace"))
    css = re.sub(r'^@import .+?;', '', css, flags=re.MULTILINE)
    css += "\n" + (ROOT / "demo.css").read_text(encoding="utf8")
    scripts = [STATIC / "camera-gallery.js", STATIC / "camera-search.js",
               ROOT / "demo.js", STATIC / "app.js"]
    if epfl:
        html = html.replace("<body>", '<body class="ep-preload"><div id="ep-loading" role="status">画面载入中…</div>')
        css += "\n" + (ROOT / "epfl.css").read_text(encoding="utf8")
        scripts.insert(2, ROOT / "epfl.js")
    return html, css, [p.read_text(encoding="utf8") for p in scripts]


def build(research=None):
    """Single-file version for file:// and the local /demo route."""
    html, css, scripts = template(bool(research))
    samples = (research or ROOT / "samples.json").read_text(encoding="utf8").replace("<", r"\u003c")
    extra = ""
    if research:
        samples, extra = _research_bundle(samples)
    tags = '<script id="demo-data" type="application/json">' + samples + '</script>\n'
    tags += "\n".join("<script>" + code + "</script>" for code in scripts)
    return html.replace("</head>", "<style>" + css + "</style></head>").replace("</body>", tags + extra + "</body>")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("destination", type=Path)
    parser.add_argument("--epfl", type=Path, help="EPFL 研究结果 JSON。默认只打包插图。")
    args = parser.parse_args()
    args.destination.parent.mkdir(parents=True, exist_ok=True)
    args.destination.write_text(build(args.epfl), encoding="utf8")
