"""Build de-identified, illustrated example data with the installed MetaEye encoder.

Run only to update the samples. The public page needs neither weights nor photos.
"""
import base64
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageDraw

from webapp.model_registry import models
from webapp.reid_runtime import load_reid


# label, top, bottom, bag/trim, hairstyle
LOOKS = (
    ("黄外套", "#f3ae33", "#374760", "#844322", "cap"),
    ("蓝上衣", "#3063ad", "#ded4bd", "#dce3eb", "short"),
    ("红外套", "#b84144", "#282e3a", "#222d40", "long"),
    ("浅色上衣", "#e2e7dc", "#497f76", "#26614e", "short"),
)
# Elapsed seconds, camera, look, pose. Every ten seconds is a separate segment.
SAMPLES = (
    (3, 0, 0, 1), (14, 0, 1, 2), (26, 1, 3, 1), (38, 1, 0, 2),
    (45, 0, 2, 1), (58, 2, 1, 3), (66, 2, 0, 3), (73, 2, 3, 2),
    (82, 1, 2, 2), (94, 0, 3, 3), (102, 1, 1, 1), (115, 2, 2, 3),
)
CAMERAS = ("南门", "连廊", "图书馆")


def figure(look, pose):
    """An original illustration on transparent background, including a walking pose."""
    _, jacket, pants, accent, hair = LOOKS[look]
    image = Image.new("RGBA", (128, 286))
    d = ImageDraw.Draw(image)
    skin, black = "#d19b77", "#232d38"
    def line(points, color, width):
        d.line(points, fill=color, width=width, joint="curve")

    def box(x, y, right, bottom, color, radius=4):
        d.rounded_rectangle((x, y, right, bottom), radius=radius, fill=color)

    step = (5, 13, -5, 9)[pose]
    shift = (0, 5, -3, 4)[pose]
    for sign in (-1, 1):
        x = 64 + sign * (15 + step)
        line([(64 + sign * 14, 136), (64 + sign * 16 + shift, 206), (x, 265)], pants, 24)
        box(x - 11, 255, x + 10, 271, "#ecdfc9")
        box(x - 12, 263, x + 18, 277, black, 5)
        line([(x - 11, 277), (x + 17, 277)], "#ece8de", 3)
    box(36, 126, 92, 174, pants, 9)
    if hair == "long":
        box(38, 10, 88, 88, black, 20)
    for side in (-1, 1):
        x = 64 + 43 * side - shift
        line([(64 + 26 * side, 68), (64 + 42 * side, 109), (x, 149)], jacket, 18)
        box(x - 7, 145, x + 6, 164, skin, 6)
        line([(x - 8, 143), (x + 7, 143)], accent, 4)
    box(53, 37, 75, 68, skin)
    d.polygon([(31, 64), (52, 54), (65, 62), (77, 54), (97, 65), (93, 150), (34, 150)], jacket)
    line([(36, 147), (92, 147)], accent, 5)
    if look == 1:
        for y in (80, 93, 106):
            line([(32, y), (94, y)], accent, 5)
    else:
        line([(64, 62), (64, 147)], accent, 2)
        for x in (42, 77):
            line([(x, 123), (x + 10, 119)], accent, 3)
    if look in (0, 2):
        line([(87, 62), (36, 135)], black, 6)
        box(25, 118, 57, 153, black, 7)
        box(29, 127, 53, 143, "#495564", 3)
    x = 64 + shift
    box(x - 17, 12, x + 17, 53, skin, 16)
    box(x - 20, 5, x + 18, 26, black, 11)
    box(x - 19, 16, x - 11, 35, black)
    if hair == "cap":
        box(x - 21, 3, x + 19, 21, accent, 11)
        box(x - 21, 16, x + 28, 22, "#b65720")
    if pose == 2:
        image = image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return image


def compose(camera, look, pose):
    colors = ("#bfcfcd", "#ccc0ac", "#afbfcf")
    img = Image.new("RGB", (768, 432), colors[camera])
    pen = ImageDraw.Draw(img)
    for i in range(-1, 6):
        x = 165 * i + camera * 36
        pen.rectangle((x, 19, x + 124, 223), "#52717b")
        pen.rectangle((x + 7, 26, x + 118, 216), "#77929b")
        pen.polygon([(x + 12, 28), (x + 77, 28), (x + 11, 142)], "#94aeb6")
        pen.line([(x + 59, 24), (x + 59, 220)], "#4c6367", 5)
    pen.rectangle((0, 215, 768, 253), "#788889")
    pen.rectangle((0, 253, 768, 432), "#c2c2b5")
    for x in range(-1, 7):
        pen.line([(x * 142, 253), (x * 240 - 260, 432)], "#a4a8a3", 2)
    for y in (276, 328, 402):
        pen.line([(0, y), (768, y)], "#a1a6a5", 2)
    for x in (52, 717):
        pen.rectangle((x - 18, 207, x + 18, 278), "#735342")
        for k in range(3):
            pen.ellipse((x - 43 + k * 16, 153 - k * 12, x + 12 + k * 14, 215), "#426859")
    other = figure((look + 1) % 4, 2).resize((84, 189))
    left = [193, 292, 469, 340][pose]
    x = 590 if left < 350 else 116
    img.paste(other, (x, 112), other)
    top = [91, 75, 106, 60][pose]
    pen.ellipse((left, top + 263, left + 128, top + 283), "#8c9693")
    person = figure(look, pose)
    img.paste(person, (left, top), person)
    rect = (left - 4, top - 4, left + 132, top + 289)
    crop = img.crop(rect)
    pen.rectangle(rect, outline="#ffb811", width=4)
    return crop, img


def jpeg(image):
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=86, optimize=True)
    return buffer.getvalue()


def data_uri(blob):
    return "data:image/jpeg;base64," + base64.b64encode(blob).decode("ascii")


def main():
    with TemporaryDirectory() as temp:
        folder = Path(temp)
        model = next(m for m in models() if m["id"] == "trajectory-cpu")
        encoder = load_reid(model, "cpu", folder / "features")

        def encode(crop, key):
            path = folder / (key + ".jpg")
            path.write_bytes(jpeg(crop))
            feature = encoder.feature({"source": "local", "path": path})
            return data_uri(path.read_bytes()), feature

        tracks, vectors, queries = [], [], []
        for i, (seconds, camera, look, pose) in enumerate(SAMPLES):
            crop, frame = compose(camera, look, pose)
            image, vector = encode(crop, f"track{i}")
            tracks.append(dict(camera=CAMERAS[camera], seconds=seconds, image=image,
                               frame=data_uri(jpeg(frame))))
            vectors.append(vector)
        for i, (name, *_) in enumerate(LOOKS):
            crop, _ = compose(1, i, 0)
            image, vector = encode(crop, f"query{i}")
            scores = [round(float(vector @ v), 6) for v in vectors]
            queries.append(dict(label=name, image=image, scores=scores))
            print(name, [(tracks[j]["seconds"], round(scores[j], 3))
                         for j in sorted(range(len(scores)), key=scores.__getitem__, reverse=True)[:5]])
        payload = dict(sha=encoder.info["model_sha256"], queries=queries, tracks=tracks)
        Path(__file__).with_name("samples.json").write_text(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf8")


if __name__ == "__main__":
    main()
