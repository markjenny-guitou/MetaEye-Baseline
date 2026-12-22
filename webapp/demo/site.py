"""Export an HTTP-only EPFL site with immutable, demand-loaded assets."""
import argparse
import base64
import gzip
from hashlib import sha256
import json
from pathlib import Path

from .bundle import _display_copy, template


def write(path, content):
    path.write_bytes(content)
    if path.suffix in (".js", ".css", ".html"):
        path.with_name(path.name + ".gz").write_bytes(gzip.compress(content, mtime=0))


def export(research, destination):
    data = json.loads(research.read_text(encoding="utf8"))
    if data.get("profile") != "epfl":
        raise ValueError("请使用 EPFL 导出的研究结果")
    assets = destination / "assets"
    assets.mkdir(parents=True, exist_ok=True)

    def asset(content, extension):
        filename = sha256(content).hexdigest()[:24] + "." + extension
        write(assets / filename, content)
        return "assets/" + filename

    def image(uri):
        # Use the same presentation quality as the single-file export.
        header, encoded = _display_copy(uri).split(",", 1)
        extension = {"data:image/webp;base64": "webp", "data:image/jpeg;base64": "jpg"}[header]
        return asset(base64.b64decode(encoded, validate=True), extension)

    for row in data["scenes"] + data["queries"] + data["tracks"]:
        row["image"] = image(row["image"])
    for track in data["tracks"]:
        track["frame"] = image(track["frame"])

    html, css, scripts = template(epfl=True)
    stylesheet = asset(css.encode("utf8"), "css")
    script = asset("\n;\n".join(scripts).encode("utf8"), "js")
    first = data["scenes"][data["queries"][0]["scene"]]["image"]
    head = (f'<link rel="stylesheet" href="{stylesheet}">\n'
            f'<script defer src="{script}"></script>\n'
            f'<link rel="preload" href="{first}" as="image" fetchpriority="high">\n')
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", r"\u003c")
    body = '<script type="application/json" id="demo-data">' + payload + "</script>"
    html = html.replace("</head>", head + "</head>").replace("</body>", body + "</body>")
    write(destination / "index.html", html.encode("utf8"))
    print(f"站点目录 {destination}，首个查询画面 {first}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("research", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    export(args.research, args.destination)
