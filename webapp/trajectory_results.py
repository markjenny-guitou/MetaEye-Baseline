"""Paged trajectory query snapshots, recording inventory and full-candidate routing."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
from datetime import datetime, timedelta, timezone
import json

from fastapi import HTTPException

from .sqlite_backup import backup_before_migration


RESULT_SIZE = 20
BUNDLE_SIZE = 8
CHINA_TIME = timezone(timedelta(hours=8))

_MATCH_COLUMNS = """query_id TEXT NOT NULL, track TEXT NOT NULL, camera TEXT NOT NULL,
    day TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL, score REAL NOT NULL,
    detail TEXT NOT NULL, decision TEXT NOT NULL DEFAULT 'pending', position INTEGER,
    PRIMARY KEY(query_id,track)"""
_SCHEMA = (
    f"CREATE TABLE query_matches ({_MATCH_COLUMNS})",
    "CREATE INDEX matches_rank ON query_matches(query_id,score DESC,start,track)",
    "CREATE INDEX matches_day ON query_matches(query_id,day)",
    "CREATE INDEX matches_camera ON query_matches(query_id,camera)",
    "CREATE UNIQUE INDEX matches_route ON query_matches(query_id,position) WHERE position IS NOT NULL",
    """CREATE TABLE query_spans (query_id TEXT, kind TEXT, seq INTEGER, detail TEXT NOT NULL,
        PRIMARY KEY(query_id,kind,seq))""",
    """CREATE TRIGGER clear_query_results AFTER DELETE ON queries BEGIN
        DELETE FROM query_matches WHERE query_id=OLD.id;
        DELETE FROM query_spans WHERE query_id=OLD.id;
    END""",
    "CREATE INDEX IF NOT EXISTS bundles_start ON bundles(start DESC,id DESC)",
)


def encoded(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _match(query_id, track, decision="pending", position=None):
    observed = datetime.fromisoformat(track.get("snapshot_at") or track["start"])
    return (query_id, track["id"], track["camera"], observed.astimezone(CHINA_TIME).date().isoformat(),
            track["start"], track["end"], track["score"], encoded(track), decision, position)


def _gaps(coverage, cameras, start, end):
    """Input spans sorted by camera and start; only one cursor per camera is needed."""
    cursors = {camera["id"]: start for camera in cameras}
    for span in coverage:
        camera = span["camera"]
        # All stored window and camera times are converted to UTC before comparison.
        left = max(start, datetime.fromisoformat(span["start"]))
        cursor = cursors.get(camera, start)
        if left > cursor:
            yield {"camera": camera, "start": cursor.isoformat(), "end": left.isoformat()}
        cursors[camera] = max(cursor, datetime.fromisoformat(span["end"]))
    for camera, cursor in cursors.items():
        if cursor < end:
            yield {"camera": camera, "start": cursor.isoformat(), "end": end.isoformat()}


def _store_spans(db, table, query_id, kind, items):
    count = 0
    for count, item in enumerate(items, 1):
        db.execute(f"INSERT INTO {table} VALUES(?,?,?,?)", (query_id, kind, count, encoded(item)))
    return count


def compact_coverage(spans):
    """Combine overlapping or contiguous coverage from the same camera and feature source."""
    current = None
    for item in spans:
        if (current and current["camera"] == item["camera"] and current.get("feature_source") == item.get("feature_source")
                and item["start"] <= current["end"]):
            current["end"] = max(current["end"], item["end"])
            current["tracks"] += item["tracks"]
        else:
            if current is not None:
                yield current
            current = dict(item)
    if current is not None:
        yield current


def save_coverage(db, result, spans, *, table="query_spans", intervals=None):
    qid = result["id"]
    result["coverage_count"] = _store_spans(db, table, qid, "coverage", compact_coverage(spans))
    if intervals is not None:
        gaps = (item for item in intervals if item["state"] != "ready")
        result["gap_count"] = _store_spans(db, table, qid, "gap", gaps)
        return
    coverage = (json.loads(row[0]) for row in db.execute(
        f"SELECT detail FROM {table} WHERE query_id=? AND kind='coverage' ORDER BY seq", (qid,)))
    gaps = _gaps(coverage, result["cameras"], datetime.fromisoformat(result["start"]),
                 datetime.fromisoformat(result["end"]))
    result["gap_count"] = _store_spans(db, table, qid, "gap", gaps)


def ensure_query_schema(db, path, existing):
    def ready():
        return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='query_matches'").fetchone()

    if ready():
        return
    db.execute("BEGIN IMMEDIATE")
    if not ready():
        if existing:
            backup_before_migration(path, "query-pages")
        for statement in _SCHEMA:
            db.execute(statement)
        for row in db.execute("SELECT id,payload FROM queries"):
            result = json.loads(row["payload"])
            tracks = result.pop("candidates", [])
            reviews = result.pop("reviews", {})
            route = {track: i for i, track in enumerate(result.pop("route", []))}
            result["retained"] = len(tracks)
            db.executemany("INSERT INTO query_matches VALUES(?,?,?,?,?,?,?,?,?,?)", (
                _match(row["id"], track, reviews.get(track["id"], "pending"), route.get(track["id"]))
                for track in tracks))
            save_coverage(db, result, sorted(result.pop("coverage", []), key=lambda x: (x["camera"], x["start"])))
            db.execute("UPDATE queries SET payload=? WHERE id=?", (encoded(result), row["id"]))
    db.commit()


def recording_page(db, page):
    total = db.execute("SELECT COUNT(*) FROM bundles").fetchone()[0]
    page = min(page, max(1, (total + BUNDLE_SIZE - 1) // BUNDLE_SIZE))
    rows = [dict(row) for row in db.execute(
        """SELECT b.*, t.images FROM bundles b LEFT JOIN bundle_image_totals t ON t.bundle=b.id
           ORDER BY b.start DESC,b.id DESC LIMIT ? OFFSET ?""", (BUNDLE_SIZE, (page - 1) * BUNDLE_SIZE))]
    by_id = {row["id"]: row for row in rows}
    for row in rows:
        row["versions"] = []
    if rows:
        params = ",".join("?" for _ in rows)
        for version in db.execute(f"""SELECT id,model,backend,device,device_name,feature_source FROM bundle_versions
                                     WHERE id IN ({params}) ORDER BY id,model""", tuple(by_id)):
            by_id[version["id"]]["versions"].append(dict(version))
    return {"bundles": rows, "bundle_total": total, "bundle_page": page, "bundle_size": BUNDLE_SIZE}


class _CameraScores:
    """Range maximum over already visited tracks, keyed by their end times."""
    empty = (float("-inf"), 0)

    def __init__(self, ends):
        self.ends = sorted(set(ends))
        self.size = len(self.ends)
        self.tree = [self.empty] * (2 * self.size)

    def add(self, end, score, index):
        node = self.size + bisect_left(self.ends, end)
        # On a tie the original DP preferred the first track in chronological order.
        self.tree[node] = max(self.tree[node], (score, -index))
        while node > 1:
            node //= 2
            self.tree[node] = max(self.tree[node * 2], self.tree[node * 2 + 1])

    def best(self, start, end):
        left = self.size + bisect_left(self.ends, start)
        right = self.size + bisect_right(self.ends, end)
        best = self.empty
        while left < right:
            if left % 2:
                best = max(best, self.tree[left])
                left += 1
            if right % 2:
                right -= 1
                best = max(best, self.tree[right])
            left //= 2
            right //= 2
        return best


def build_route(candidates, links):
    """Best chronological path using per-camera end-time indexes over eligible predecessors."""
    links = list(links)
    if not links:
        first = min(candidates, key=lambda t: (-t["score"], t["start"], t["end"], t["id"]), default=None)
        return [first["id"]] if first else []
    tracks = sorted(candidates, key=lambda item: (item["start"], item["end"], item["id"]))
    if not tracks:
        return []
    ends = [datetime.fromisoformat(t["end"]) for t in tracks]
    by_camera = defaultdict(list)
    for track, end in zip(tracks, ends):
        by_camera[track["camera"]].append(end)
    scores = {camera: _CameraScores(times) for camera, times in by_camera.items()}
    # Keep the original precedence when both explicit and bidirectional links exist.
    transitions = {}
    for link in links:
        transitions[link["source"], link["target"]] = link
        if link["bidirectional"]:
            transitions[link["target"], link["source"]] = link
    incoming = defaultdict(list)
    for (source, target), link in transitions.items():
        if source in scores:
            incoming[target].append((scores[source], timedelta(seconds=link["min_seconds"]),
                                     timedelta(seconds=link["max_seconds"])))
    totals = [t["score"] for t in tracks]
    parents = [None] * len(tracks)
    for j, track in enumerate(tracks):
        start = datetime.fromisoformat(track["start"])
        score, neg_index = max((index.best(start - maximum, start - minimum)
                                for index, minimum, maximum in incoming[track["camera"]]),
                               default=_CameraScores.empty)
        if score > 0:
            totals[j] += score
            parents[j] = -neg_index
        scores[track["camera"]].add(ends[j], totals[j], j)
    current = max(range(len(tracks)), key=totals.__getitem__)
    route = []
    while current is not None:
        route.append(tracks[current]["id"])
        current = parents[current]
    return route[::-1]


def update_route(db, query_id, links):
    rows = db.execute("""SELECT track AS id,camera,start,end,score FROM query_matches
        WHERE query_id=? AND decision!='rejected'""", (query_id,))
    route = build_route(rows, links)
    db.execute("UPDATE query_matches SET position=NULL WHERE query_id=? AND position IS NOT NULL", (query_id,))
    db.executemany("UPDATE query_matches SET position=? WHERE query_id=? AND track=?",
                   ((i, query_id, track) for i, track in enumerate(route)))


def stage_query(db):
    # Create staging tables before opening the gallery cursors: schema changes invalidate active statements.
    db.execute("CREATE TEMP TABLE staged_matches AS SELECT * FROM query_matches LIMIT 0")
    db.execute("CREATE TEMP TABLE staged_spans AS SELECT * FROM query_spans LIMIT 0")


def save_query(db, result, image, matches, spans, links, *, intervals=None):
    qid = result["id"]
    # Stage immutable metadata while reading the snapshot; no write lock on the gallery during scoring.
    db.executemany("INSERT INTO staged_matches VALUES(?,?,?,?,?,?,?,?,?,?)", (_match(qid, item) for item in matches))
    save_coverage(db, result, spans, table="staged_spans", intervals=intervals)
    result["matched"] = result["retained"] = db.execute("SELECT COUNT(*) FROM staged_matches").fetchone()[0]
    db.commit()

    db.execute("BEGIN IMMEDIATE")
    db.execute("INSERT INTO query_matches SELECT * FROM staged_matches")
    db.execute("INSERT INTO query_spans SELECT * FROM staged_spans")
    update_route(db, qid, links)
    db.execute("INSERT INTO queries VALUES(?,?,?,?)", (qid, result["created_at"], encoded(result), image))
    db.execute("DELETE FROM queries WHERE rowid IN (SELECT rowid FROM queries ORDER BY rowid DESC LIMIT -1 OFFSET 90)")


def result_page(db, query_id, page=1, day=None, camera=None, route_page=1, gap_page=1):
    row = db.execute("SELECT payload FROM queries WHERE id=?", (query_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "该查询不存在或已超出保留范围。")
    result = json.loads(row["payload"])
    filters, params = ["query_id=?"], [query_id]
    for key, value in (("day", day), ("camera", camera)):
        if value:
            filters.append(key + "=?")
            params.append(value)
    where = " AND ".join(filters)
    total = db.execute("SELECT COUNT(*) FROM query_matches WHERE " + where, params).fetchone()[0]

    def get_page(requested, total_rows):
        return min(requested, max(1, (total_rows + RESULT_SIZE - 1) // RESULT_SIZE))

    reviews = {}
    def details(cursor):
        items = []
        for row in cursor:
            items.append(json.loads(row["detail"]))
            if row["decision"] != "pending":
                reviews[row["track"]] = row["decision"]
        return items

    page = get_page(page, total)
    result["candidates"] = details(db.execute(f"""SELECT track,detail,decision FROM query_matches WHERE {where}
        ORDER BY score DESC,start,track LIMIT ? OFFSET ?""", (*params, RESULT_SIZE, (page-1)*RESULT_SIZE)))
    route_total = db.execute("SELECT COUNT(*) FROM query_matches WHERE query_id=? AND position IS NOT NULL",
                             (query_id,)).fetchone()[0]
    route_page = get_page(route_page, route_total)
    route_items = details(db.execute("""SELECT track,detail,decision FROM query_matches WHERE query_id=?
        AND position IS NOT NULL ORDER BY position LIMIT ? OFFSET ?""", (query_id, RESULT_SIZE, (route_page-1)*RESULT_SIZE)))
    edges = [list(r) for r in db.execute("""SELECT DISTINCT a.camera,b.camera FROM query_matches a JOIN query_matches b
        ON b.query_id=a.query_id AND b.position=a.position+1 WHERE a.query_id=? AND a.position IS NOT NULL""", (query_id,))]
    def facets(key):
        return [dict(r) for r in db.execute(f"""SELECT {key}, COUNT(*) AS total FROM query_matches
            WHERE query_id=? GROUP BY {key} ORDER BY {key}""", (query_id,))]

    def spans(kind, part):
        return [json.loads(r[0]) for r in db.execute("""SELECT detail FROM query_spans
            WHERE query_id=? AND kind=? ORDER BY seq LIMIT ? OFFSET ?""",
            (query_id, kind, RESULT_SIZE, (part-1)*RESULT_SIZE))]
    gap_page = get_page(gap_page, result["gap_count"])
    result.update(page=page, page_size=RESULT_SIZE, filtered=total, day=day, camera=camera, days=facets("day"),
                  camera_counts=facets("camera"), reviews=reviews, route=[t["id"] for t in route_items],
                  route_page=route_page, route_total=route_total, route_items=route_items, route_edges=edges,
                  coverage=spans("coverage", 1), gaps=spans("gap", gap_page), gap_page=gap_page)
    return result
