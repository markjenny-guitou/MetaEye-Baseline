"""Read local capture evidence using the same display order as the video indexer."""

from fractions import Fraction
from io import BytesIO
from itertools import chain

from PIL import Image, ImageDraw


def check_frame(frame, reference):
    if frame.width == reference.width and frame.height == reference.height:
        if reference.pts is None:
            return
        source_time = reference.pts * Fraction(reference.time_base_num, reference.time_base_den)
        if frame.pts is not None and frame.time_base is not None and frame.pts * frame.time_base == source_time:
            return
    raise ValueError("原录像与入库时的帧位置或画面尺寸不一致。")


def _frame_jpeg(image, reference, marked):
    if image.size != (reference.width, reference.height):
        raise ValueError("原帧证据尺寸与入库记录不一致。")
    x1, y1, x2, y2 = reference.bbox
    if marked:
        ImageDraw.Draw(image).rectangle((x1, y1, x2 - 1, y2 - 1), outline="#ffbf47",
                                        width=max(2, image.width // 360))
    data = BytesIO()
    image.save(data, "JPEG", quality=90)
    return data.getvalue()


def render_saved_frame(path, reference):
    with Image.open(path) as image:
        return _frame_jpeg(image.convert("RGB"), reference, True)


def render_frame(path, reference, *, marked=True):
    import av

    with av.open(str(path)) as container:
        for index, frame in enumerate(container.decode(video=0)):
            if index != reference.index:
                continue
            check_frame(frame, reference)
            return _frame_jpeg(frame.to_image().convert("RGB"), reference, marked)
    raise ValueError("原录像与入库时的帧位置或画面尺寸不一致。")


def _window_frames(segment, window_start, window_end):
    import av

    with av.open(str(segment.path)) as container:
        if not container.streams.video:
            return
        stream = container.streams.video[0]
        decoder = container.decode(stream)
        first = next(decoder, None)
        if first is None:
            return
        fps = float(stream.average_rate or 25)
        first_time = first.time
        segment_start = segment.start.timestamp()
        left = max(0, window_start - segment_start)
        # Seek from the first display timestamp, preserving the indexer's origin.
        seeked = left > 1 and first_time is not None
        if seeked:
            container.seek(int((first_time + left) / stream.time_base), stream=stream, backward=True)
            frames = container.decode(stream)
        else:
            frames = chain([first], decoder)
        for index, frame in enumerate(frames):
            if frame.time is not None and first_time is not None:
                offset = float(frame.time - first_time)
            elif seeked:
                continue
            else:
                offset = index / fps
            instant = segment_start + offset
            if instant >= window_end:
                break
            if instant >= window_start:
                yield instant, frame


def render_clip(segment, neighbors, offset):
    """Encode at most six seconds around the candidate as a browser-playable MP4."""
    import av

    center = segment.start.timestamp() + offset
    left, right = center - 3.0, center + 3.0
    before, after = neighbors
    # All permitted sources share the same recording session. Avoid opening
    # adjoining files unless their time spans can intersect the requested clip.
    sources = []
    if before is not None and left < segment.start.timestamp():
        sources.append(before)
    sources.append(segment)
    if after is not None and after.start.timestamp() < right:
        sources.append(after)

    output = BytesIO()
    with av.open(output, mode="w", format="mp4") as container:
        encoder = None
        first_slot = last_slot = None
        for source in sources:
            for moment, frame in _window_frames(source, left, right):
                slot = int((moment - left) * 12)
                if last_slot is not None and slot <= last_slot:
                    continue
                if encoder is None:
                    try:
                        encoder = container.add_stream("libx264", rate=12)
                    except ValueError:
                        encoder = container.add_stream("libopenh264", rate=12)
                    scale = min(1.0, 960 / frame.width, 720 / frame.height)
                    encoder.width = max(2, int(frame.width * scale) // 2 * 2)
                    encoder.height = max(2, int(frame.height * scale) // 2 * 2)
                    encoder.pix_fmt = "yuv420p"
                    if encoder.codec_context.name == "libx264":
                        encoder.options = {"preset": "veryfast", "crf": "24"}
                    first_slot = slot
                resized = frame.reformat(width=encoder.width, height=encoder.height, format="yuv420p")
                resized.pict_type = 0
                resized.pts = slot - first_slot
                resized.time_base = Fraction(1, 12)
                for packet in encoder.encode(resized):
                    container.mux(packet)
                last_slot = slot
        if encoder is None:
            raise ValueError("该候选附近没有可解码的视频画面。")
        for packet in encoder.encode():
            container.mux(packet)
    return output.getvalue()
