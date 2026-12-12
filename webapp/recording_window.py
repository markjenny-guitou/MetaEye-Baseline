"""Classify the same half-open UTC intervals for the timeline and query snapshots."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from .trajectory_store import utc


PRIORITY = ("ready", "partial", "features", "version", "unchecked", "processing", "pending",
            "recording", "failed", "incomplete", "expired", "empty", "unknown")


def partition(events, start, end):
    for camera, points in sorted(events.items()):
        active = Counter()
        previous = None
        left = start
        points.setdefault(end, Counter())
        for right in sorted(points):
            if left < right:
                state = next((key for key in PRIORITY if active[key]), "absent")
                if previous and previous["state"] == state:
                    previous["end"] = right
                else:
                    if previous:
                        yield previous
                    previous = dict(camera=camera, start=left, end=right, state=state)
            active.update(points[right])
            left = right
        if previous:
            yield previous


def describe(db, workspace, start, end, sha, scope, modality):
    cameras = dict(db.execute("SELECT id,name FROM cameras WHERE ?='all' OR modality!=?", (scope, modality)))
    events = {key: defaultdict(Counter) for key in cameras}
    spans = []
    errors = {}

    def add(camera, left, right, state):
        nonlocal last_recorded
        cameras.setdefault(camera, camera)
        if camera not in events:
            events[camera] = defaultdict(Counter)
        if state not in ("expired", "unknown"):
            last_recorded = max(last_recorded or right, right)
        left, right = max(start, left), min(end, right)
        if left < right:
            events[camera][left][state] += 1
            events[camera][right][state] -= 1

    # Include only the requested interval plus the most recent endpoints for navigation.
    args = (scope, modality, sha, sha)
    where = """ FROM bundles b JOIN cameras c ON c.id=b.camera
        WHERE (?='all' OR c.modality!=?) AND b.tracks>0 AND (b.model=? OR EXISTS
        (SELECT 1 FROM reid_bundles v WHERE v.bundle=b.id AND v.model=?))"""
    latest = db.execute("SELECT MAX(b.end)" + where, args).fetchone()[0]
    latest_start = None
    if latest:
        latest_start = latest
        floor = utc(datetime.fromisoformat(latest) - timedelta(minutes=10))
        for left, right in db.execute("SELECT b.start,b.end" + where +
                                      " AND b.end>? ORDER BY b.end DESC", (*args, floor)):
            if right < latest_start:
                break
            latest_start = max(floor, min(left, latest_start))
    last_recorded = db.execute("""SELECT MAX(b.end) FROM bundles b JOIN cameras c ON c.id=b.camera
        WHERE ?='all' OR c.modality!=?""", args[:2]).fetchone()[0]
    rows = db.execute("""SELECT b.camera,b.start,b.end,b.tracks,tot.images,
        CASE WHEN b.model=? THEN 'original' ELSE v.feature_source END AS source,
        b.model IS NOT NULL OR EXISTS(SELECT 1 FROM reid_bundles r WHERE r.bundle=b.id) AS encoded
        FROM bundles b JOIN cameras c ON c.id=b.camera
        LEFT JOIN bundle_image_totals tot ON tot.bundle=b.id
        LEFT JOIN reid_bundles v ON v.bundle=b.id AND v.model=?
        WHERE (?='all' OR c.modality!=?) AND b.start<? AND b.end>? ORDER BY b.camera,b.start""",
                      (sha, sha, scope, modality, end, start))
    for row in rows:
        if not row["tracks"]:
            state = "expired" if row["images"] else "empty"
        elif row["source"]:
            state = "partial" if (row["images"] or 0) > row["tracks"] else "ready"
            spans.append(dict(camera=row["camera"], start=row["start"], end=row["end"],
                              tracks=row["tracks"], feature_source=row["source"]))
        elif not row["encoded"]:
            state = "features"
        else:
            state = "version" if sha else "unchecked"
        add(row["camera"], row["start"], row["end"], state)

    path = workspace / "capture" / "capture.sqlite"
    if path.is_file():
        from capture.queue import SegmentQueue
        now = utc(datetime.now(timezone.utc))
        for camera, left, right, state, error in SegmentQueue(path.parent).recording_windows(scope, modality):
            if not right:
                if state == "recording":
                    right = now
                else:
                    # A legacy queue row proves the start, but cannot prove the duration.
                    right = utc(datetime.fromisoformat(left) + timedelta(microseconds=1))
                    if state not in ("failed", "incomplete", "expired"):
                        state = "unknown"
            if error and left < end and right > start:
                errors[camera, max(left, start), state] = error
            add(camera, left, right, state)
    intervals = list(partition(events, start, end))
    for item in intervals:
        detail = errors.get((item["camera"], item["start"], item["state"]))
        if detail:
            item["detail"] = detail
    return dict(cameras=[dict(id=k, name=v) for k, v in cameras.items()], latest=latest,
                latest_start=latest_start, last_recorded=last_recorded, spans=spans, intervals=intervals)
