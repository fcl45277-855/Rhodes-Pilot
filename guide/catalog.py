"""Index the video notes and the places where policies cite them. No network access."""
from collections import defaultdict
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sqlite3

_BV = re.compile(r"BV[A-Za-z0-9]{10}(?![A-Za-z0-9])")
_STAMP = r"(?:\d{1,2}:)?\d{1,3}:[0-5]\d"
_TIMES = re.compile(rf"(?<![\d:]){_STAMP}(?:\s*[-—–~至～]\s*{_STAMP})?(?![\d:])")
_HEADING = re.compile(r"^#{1,6}\s+(.+)")
_UP = re.compile(r"(?:UP主?|作者)[：: \t]+([^\s，。、；：,;|｜/（()）【】《》「」·*`]{1,30})")
_TOPIC = {
    "商店与存取款": "商店|黄店|绿店|行商|取钱|存钱|存款|取款|投资",
    "路线与行动力": "路线|行动力|走格|走法|绕路|节点|地图|小八界",
    "零件与估价": "零件|板藤|估价|扩容|蓝图|箱容量",
    "藏品": "藏品|遗物|收藏品",
    "招募与晋升": "抓位|招募|干员选择|晋升|先行一步|精二",
    "分队与开局": "分队|开局|鹿开|洁开|机械师开",
    "关卡与站位": "关卡|站位|部署|紧急作战|打法|摆法|低配|技能轴",
    "事件与居民": "不期而遇|事件|居民|实托邦|是托邦|误入奇境|误入奇景",
    "追猎": "追猎|追击",
    "结局": "结局|连打|终局",
}
_SQUADS = ("指挥 特勤 后勤 矛头 突击战术 堡垒战术 远程战术 破坏战术 高台突破 地面突破 "
           "本源研修 文明开化 开拓者 多边贸易 地质调查 团结阵线 踏足遍历").split()


VIDEO_PATTERNS = ("knowledge/**/*.md", "knowledge/**/*.json",
                  "blackflow/pilot_live/policy_data.json",
                  "blackflow/pilot_live/policy_overlays/*.json",
                  "blackflow/pilot_live/specs/*.json",
                  "blackflow/pilot_live/bfpilot/*.py",
                  "blackflow/planner_ai/feature_rules.json",
                  "blackflow/fighter/fighter_core/rules/*.json")


def inputs(root: Path):
    """Only published material. Avoid run logs, tests and local recordings."""
    for pattern in VIDEO_PATTERNS:
        yield from sorted(root.glob(pattern))


def _json(value):
    return json.dumps(value, ensure_ascii=False)


@dataclass
class _Video:
    notes: set = field(default_factory=set)
    paths: set = field(default_factory=set)
    text: list = field(default_factory=list)
    citations: list = field(default_factory=list)
    labels: list = field(default_factory=list)
    profile_squads: list = field(default_factory=list)

    def record(self, bv, count):
        # Use descriptive notes in preference to tags inferred from incidental citations.
        _, title, author = max(self.labels, default=(0, "", ""))
        if not author:
            author = next((a for _, _, a in sorted(self.labels, reverse=True) if a), "")
        content = "\n".join([title] + (self.text or self.citations + self.profile_squads))
        topics = [key for key, regex in _TOPIC.items() if re.search(regex, content)]
        squads = [name + "分队" for name in _SQUADS
                  if (name if len(name) >= 3 else name + "分队") in content
                  or (name == "文明开化" and "野人队" in content)]
        return (bv, title, author, _json(topics), _json(squads), _json(sorted(self.paths)),
                _json(sorted(self.notes)), count, bool(self.notes))


def _note_label(path, lines):
    header = "\n".join(lines[:10]).replace("**", "")
    match = _UP.search(header)
    parts = path.stem.split("_")
    author = parts[1] if len(parts) > 2 and parts[1] != "幻术杯" else ""
    if match and (not author or author in match[1]):
        author = match[1]
    title = next((line[2:].strip() for line in lines if line.startswith("# ")), "")
    if author:
        # Underscores in an uploader's name can also be filename separators.
        for i in range(len(parts)-1, 2, -1):
            candidate = "_".join(parts[1:i])
            if candidate in title and len(candidate) > len(author):
                author = candidate
                break
    explicit = re.search(r"(?:^|[；;])(?:-\s*)?(?:视频)?标题[：:]\s*([^；;\n]+)", header, re.M)
    title = _BV.sub("", explicit[1] if explicit else title).replace("（）", "").strip(" ·｜|—-")
    if author and title.startswith(author + "_"):
        author += "_" * (len(title[len(author):]) - len(title[len(author):].lstrip("_")))
    if author and title.startswith(author):
        title = title[len(author):].lstrip(" ：:·｜|—-")
    if author and title.endswith("（" + author + "）"):
        title = title[:-len(author)-2].rstrip()
    if author and title.endswith("— " + author):
        title = title[:-len(author)-2].rstrip(" —")
    if title.startswith("（") and "）｜" in title:
        title = title.split("）｜", 1)[1]
    quoted = re.fullmatch(r"《(.+)》|「(.+)」(?:总结)?", title)
    if quoted:
        title = quoted[1] or quoted[2]
    if re.search("评论区|vod决策|补读|补充|补帧|补学|第三轮|逐帧", path.stem + title):
        score = 1
    else:
        score = 5 if explicit or quoted else 4
    return score, title, author


def _profile_labels(path, raw, videos):
    profile = json.loads(raw)
    if isinstance(profile, dict):
        for source in profile.get("sources", []):
            if isinstance(source, dict) and _BV.fullmatch(str(source.get("id", ""))):
                video = videos[source["id"]]
                video.labels.append((3, source.get("title") or "", source.get("up") or ""))
                video.profile_squads.append(str(profile.get("squad", "")))


def _timestamps(line, bv, matches):
    # One code line can attribute different ranges to different videos.
    if len(matches) > 1:
        chunks = []
        for i, m in enumerate(matches):
            if m[0] == bv:
                end = matches[i+1].start() if i+1 < len(matches) else len(line)
                chunks.append(line[m.end():end])
        line = " ".join(chunks)
    if "时长" in line or re.search(r"(?:发布|投稿)[于：: ]*\d{4}|^\|\s*BV\w+\s*\||20\d\d-\d\d-\d\d", line):
        return []
    return list(dict.fromkeys(_TIMES.findall(line)))


def _rows(root, videos, paths):
    for path in paths:
        relative = path.relative_to(root).as_posix()
        raw = path.read_text(encoding="utf-8-sig")
        owners = _BV.findall(path.stem) if relative.startswith("knowledge/sources/") else []
        if not owners and "BV" not in raw:
            continue
        lines = raw.splitlines()
        if path.match("squad_profile_*.json"):
            _profile_labels(path, raw, videos)
        for bv in owners:
            videos[bv].notes.add(relative)
            videos[bv].paths.add(relative)
            if len(owners) == 1:
                videos[bv].labels.append(_note_label(path, lines))
        section = path.stem
        for n, raw_line in enumerate(lines, 1):
            line = raw_line.strip()
            if not line or re.fullmatch(r"[\s:|*-]+", line):
                continue
            heading = _HEADING.match(line)
            if heading:
                section = heading[1]
            matches = list(_BV.finditer(line))
            codes = {m[0] for m in matches}
            if not codes.intersection(owners):
                codes.update(owners)
            if not codes:
                continue
            for bv in sorted(codes):
                video = videos[bv]
                video.paths.add(relative)
                if bv in owners:
                    kind = "笔记"
                    video.text.append(line)
                    if len(owners) > 1 and line.startswith("|"):
                        cells = [c.strip() for c in line.strip("|").split("|")]
                        if len(cells) >= 3 and cells[0] == bv:
                            video.labels.append((3, cells[2], cells[1]))
                else:
                    kind = "策略" if relative.startswith("blackflow/") else "引用"
                    video.citations.append(line)
                    if len(matches) == 1 and (author := _UP.search(line)):
                        video.labels.append((0, "", author[1]))
                yield bv, relative, n, section, kind, _json(_timestamps(line, bv, matches)), line


def build(db: sqlite3.Connection, root: Path, paths=None):
    """Rebuild inside the caller's transaction, without an implicit commit."""
    db.execute("CREATE TABLE IF NOT EXISTS guide_videos (bv TEXT PRIMARY KEY, title, author, "
               "topics, squads, paths, note_paths, reference_count, has_notes)")
    db.execute("CREATE TABLE IF NOT EXISTS guide_video_refs (bv, path, first INTEGER, section, "
               "kind, times, excerpt, PRIMARY KEY (bv,path,first)) WITHOUT ROWID")
    db.execute("CREATE INDEX IF NOT EXISTS refs_by_path ON guide_video_refs(path)")
    db.execute("CREATE TABLE IF NOT EXISTS guide_video_sources (bv, path, is_note, cited, labels, squads, "
               "PRIMARY KEY (bv,path)) WITHOUT ROWID")
    db.execute("CREATE INDEX IF NOT EXISTS videos_by_path ON guide_video_sources(path)")
    db.execute("DELETE FROM guide_video_refs")
    db.execute("DELETE FROM guide_videos")
    db.execute("DELETE FROM guide_video_sources")
    return refresh(db, root, inputs(root) if paths is None else paths, ())


def refresh(db, root, paths, removed):
    """Recompute each affected video from all its surviving notes and citations."""
    affected = set()
    for relative in removed:
        affected.update(row[0] for row in db.execute(
            "SELECT bv FROM guide_video_sources WHERE path=?", (relative,)))
        db.execute("DELETE FROM guide_video_sources WHERE path=?", (relative,))
        db.execute("DELETE FROM guide_video_refs WHERE path=?", (relative,))
    for path in paths:
        relative = path.relative_to(root).as_posix()
        videos = defaultdict(_Video)
        db.executemany("INSERT INTO guide_video_refs VALUES (?,?,?,?,?,?,?)", _rows(root, videos, [path]))
        # Profiles can name an uploader without contributing any searchable passage.
        db.executemany("INSERT INTO guide_video_sources VALUES (?,?,?,?,?,?)", (
            (bv,relative,bool(v.notes),bool(v.paths),_json(v.labels),_json(v.profile_squads))
            for bv,v in videos.items()))
        affected.update(videos)

    for bv in sorted(affected):
        sources = db.execute("SELECT path,is_note,cited,labels,squads FROM guide_video_sources WHERE bv=?",
                             (bv,)).fetchall()
        if not sources:
            db.execute("DELETE FROM guide_videos WHERE bv=?", (bv,))
            continue
        video = _Video()
        for path, is_note, cited, labels, squads in sources:
            if is_note:
                video.notes.add(path)
            if cited:
                video.paths.add(path)
            video.labels.extend(json.loads(labels))
            video.profile_squads.extend(json.loads(squads))
        for kind, line in db.execute("SELECT kind,excerpt FROM guide_video_refs WHERE bv=?", (bv,)):
            (video.text if kind == "笔记" else video.citations).append(line)
        count = len(video.text) + len(video.citations)
        db.execute("INSERT OR REPLACE INTO guide_videos VALUES (?,?,?,?,?,?,?,?,?)", video.record(bv,count))
    total, with_notes = db.execute("SELECT count(*),coalesce(sum(has_notes),0) FROM guide_videos").fetchone()
    notes = db.execute("SELECT count(DISTINCT path) FROM guide_video_sources WHERE is_note").fetchone()[0]
    refs = db.execute("SELECT count(*) FROM guide_video_refs").fetchone()[0]
    return dict(videos=total, videos_with_notes=with_notes, videos_referenced_only=total-with_notes,
                video_notes=notes, video_references=refs)


def _excerpt(line, terms):
    if len(line) <= 360:
        return line
    offsets = [line.lower().find(term) for term in terms if term in line.lower()]
    start = max(0, min(offsets or [0]) - 80)
    return ("…" if start else "") + line[start:start+360] + ("…" if len(line) > start+360 else "")


def lookup(db: sqlite3.Connection, query: str, limit=20):
    """Find BV identifiers, authors, themes or terms from a source, with line links."""
    terms = list(dict.fromkeys(query.lower().split()))[:12]
    # Match all words in the same video, even when the author and decision occur on different lines.
    score = defaultdict(int)
    candidates = {}
    fields = ("bv", "title", "author", "topics", "squads", "paths", "note_paths", "reference_count")
    for row in db.execute("SELECT " + ",".join(fields) + " FROM guide_videos"):
        video = dict(zip(fields, row))
        for key in ("topics", "squads", "paths", "note_paths"):
            video[key] = json.loads(video[key])
        bv = video["bv"]
        video["url"] = f"https://www.bilibili.com/video/{bv}/"
        video["coverage"] = "有专篇" if video["note_paths"] else "仅引用"
        candidates[bv] = video

    all_authors = {bv: v["author"].lower() for bv, v in candidates.items()}
    for term in list(terms):
        if _BV.fullmatch(term.upper()):
            candidates = {bv: v for bv, v in candidates.items() if bv.lower() == term}
            terms.remove(term)
    for term in list(terms):
        authors = {bv for bv, name in all_authors.items() if term in name}
        if authors and len(term) >= 2:
            candidates = {bv: v for bv, v in candidates.items() if bv in authors}
            terms.remove(term)
            continue
        found = set()
        for bv, video in candidates.items():
            primary = " ".join([bv, video["title"], video["author"]]).lower()
            if term in primary:
                score[bv] += 20
            elif term in " ".join(video["topics"] + video["squads"]):
                score[bv] += 8
            elif term in " ".join(video["note_paths"]).lower():
                score[bv] += 2
            else:
                continue
            found.add(bv)
        if len(found) < len(candidates):
            for bv, count in db.execute(
                    "SELECT bv, count(*) FROM guide_video_refs WHERE instr(lower(excerpt),?) GROUP BY bv", (term,)):
                score[bv] += min(6, count)
                found.add(bv)
        candidates = {bv: v for bv, v in candidates.items() if bv in found}
        if not candidates:
            return []

    if not query.strip():
        # Start with guides that are cited in the actual strategy files.
        score.update(db.execute("SELECT bv, count(*) FROM guide_video_refs WHERE kind='策略' GROUP BY bv"))
    ranked = sorted(candidates, key=lambda bv: (-score[bv], not candidates[bv]["note_paths"], bv))
    hits = []
    for bv in ranked[:max(0, int(limit))]:
        video = candidates[bv]
        relevance = " + ".join(
            "(CASE WHEN instr(lower(excerpt),?) BETWEEN 1 AND 12 THEN 4 "
            "WHEN instr(lower(excerpt),?)>0 THEN 3 ELSE 0 END)" for _ in terms) or "(0+0)"
        rows = db.execute(
            "SELECT path,first,section,kind,times,excerpt FROM guide_video_refs WHERE bv=? "
            f"ORDER BY {relevance} DESC, kind='笔记' DESC, times!='[]' DESC, path, first LIMIT 6",
            (bv, *(term for term in terms for _ in range(2))))
        video["refs"] = [dict(path=path, first=n, last=n, section=section, kind=kind,
                              times=json.loads(times), excerpt=_excerpt(line, terms))
                         for path, n, section, kind, times, line in rows]
        hits.append(video)
    return hits
