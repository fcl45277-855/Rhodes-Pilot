"""Local section retrieval. Store original lines separately from normalized FTS terms."""
from collections import Counter
import atexit
from contextlib import closing
from functools import lru_cache
import hashlib
import json
import os
from fnmatch import translate
from pathlib import Path
import re
import sqlite3
import threading
import time
import unicodedata

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / ".runtime/guide/index.sqlite3"
PILOT = ROOT / "blackflow/pilot_live"
GAME = ROOT / "blackflow/blackflow.db"
VERSION = "guide-v4"
LOCK = threading.Lock()
ALIASES = {
    "墨菲斯": "莫菲丝", "莫菲斯": "莫菲丝", "诺维尔": "诺威尔", "诺为尔": "诺威尔",
    "塔鲁拉": "塔露拉", "东河": "冻河", "是托邦": "实托邦", "误入奇景": "误入奇境",
    "绿商": "绿店", "诡异行商": "绿店", "诡意行商": "绿店", "秘境行商": "黄店",
    "小8界": "小八界", "小八戒": "小八界", "小鹿开": "机械师开", "鹿开": "机械师开",
    "野人队": "文明开化", "杰哥": "安洁莉娜", "洁开": "安洁莉娜开",
    "6星": "六星", "5星": "五星", "4星": "四星", "精英化二": "精二", "精2": "精二",
    "源石锭": "锭", "原石锭": "锭", "1层": "一层", "2层": "二层", "3层": "三层",
    "4层": "四层", "5层": "五层", "6层": "六层", "4节点": "四节点", "板滕": "板藤",
    "零件箱容量": "扩容", "收藏品": "藏品", "公招": "公开招募", "肉鸽": "集成战略",
    "离店": "出店", "最后一根": "最后一株", "行动点": "行动力",
}
ALIAS_RX = re.compile("|".join(map(re.escape, sorted(ALIASES, key=len, reverse=True))))
WORDS = re.compile(r"[a-z0-9]+|[\u3400-\u9fff]+")
NOISE = re.compile(r"请问|帮我|我想知道|为什么|怎么办|怎么|有没有|是不是|可以吗|到底|应不应该|应该|什么时候|怎样|如何|能不能|必须|需要|选择|推荐|能否|哪些|什么|多少|哪个|这个|这局|现在|的问题|该不该")
HEADING = re.compile(r"^(#{1,6})\s+(.+)")
BV = re.compile(r"BV[0-9A-Za-z]{10}(?![0-9A-Za-z])")


def norm(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"(?<=\d)\s*(?=[锭层星节])", "", text)
    return ALIAS_RX.sub(lambda m: ALIASES[m[0]], text)


def terms(text):
    for word in WORDS.findall(text):
        if word.isascii():
            yield word
        elif len(word) >= 2:
            for i in range(len(word)-1):
                yield word[i:i+2]


TEXT_PATTERNS = ("knowledge/**/*.md", "references/**/*.md", "docs/**/*.md",
                 "blackflow/pilot_live/policy_overlays/*.json",
                 "blackflow/pilot_live/specs/squad_profile_*.json",
                 "blackflow/pilot_live/policy_data.json")


def inputs():
    for pattern in TEXT_PATTERNS:
        yield from sorted(ROOT.glob(pattern))
    yield GAME


def sections(lines, title):
    section = title
    start = None
    size = 0
    fence = None
    for i, line in enumerate(lines, 1):
        mark = re.match(r"^\s*(`{3,}|~{3,})",line)
        m = None if fence else HEADING.match(line)
        if mark and not fence:
            fence = mark[1]
        elif mark and mark[1].startswith(fence):
            fence = None
        boundary = bool(m) or (size > 210 and not line.strip()) or (size + len(line) > 460)
        if boundary and start is not None:
            yield start, i-1, section, "\n".join(lines[start-1:i-1])
            start, size = None, 0
        if m:
            section = m[2].strip()
        elif line.strip() and not re.fullmatch(r"[\s:|*-]+",line):
            start = start or i
            size += len(line)
    if start:
        yield start, len(lines), section, "\n".join(lines[start-1:])


def records(path):
    relative = path.relative_to(ROOT).as_posix()
    if path == GAME:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as game:
            for table, field, kind in [("rc_scrap","desc_plain","零件"), ("rc_relics","usage_plain","藏品"),
                                       ("rc_squads","usage_plain","分队")]:
                for key, name, desc in game.execute(f"SELECT id,name,{field} FROM {table} ORDER BY id"):
                    if not name or not desc or (table=="rc_relics" and name.endswith("分队")):
                        continue
                    yield relative, "数据", name, f"{kind} · {table}/{key}", 0, 0, name + "　" + desc
        return
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    if path.suffix == ".json":
        for i, line in enumerate(lines,1):
            text = line.strip().rstrip(",")
            if len(text) > 15 and re.search(r"[\u3400-\u9fff]{4}", text):
                yield relative, "配置", path.stem, "策略条目", i, i, text
        return
    kind = {"sources":"笔记","stages":"关卡","levels":"关卡","integrated":"手册",
            "docs":"工具","references":"工具"}.get(path.parent.name, "专题")
    title = next((x[2:].strip()[:98] for x in lines[:10] if x.startswith("# ")), path.stem)
    for first,last,section,body in sections(lines,title):
        if body.strip():
            yield relative, kind, title, section[:104], first, last, body


def indexed(paths):
    for path in paths:
        for row in records(path):
            body = " ".join(terms(norm(row[-1])))
            if body:
                label = " ".join(terms(norm(row[2]+" "+row[3])))
                yield (*row, label, body)


@lru_cache(maxsize=16)
def _patterns(text_patterns, video_patterns):
    """Compile only the patterns. New, replaced and removed files must be visible on the next turn."""
    groups = {}
    for index, patterns in enumerate((text_patterns, video_patterns)):
        for pattern in patterns:
            base, mask = pattern.rsplit("/", 1)
            groups.setdefault(base, ([], []))[index].append(translate(mask))
    flags = re.I if os.name == "nt" else 0
    def compile_group(masks):
        return re.compile("|".join(masks), flags).match if masks else None
    return tuple((base, compile_group(t), compile_group(v)) for base, (t, v) in groups.items())


def _source_names(video_patterns):
    text, videos = set(), set()
    def add(base, names, is_text, is_video):
        for name in names:
            if is_text and is_text(name):
                text.add(base + "/" + name)
            if is_video and is_video(name):
                videos.add(base + "/" + name)

    for base, is_text, is_video in _patterns(tuple(TEXT_PATTERNS), tuple(video_patterns)):
        if base.endswith("/**"):
            prefix = os.fspath(ROOT) + os.sep
            for folder, _, names in os.walk(ROOT / base[:-3]):
                rel = folder[len(prefix):].replace(os.sep, "/")
                add(rel, names, is_text, is_video)
        else:
            try:
                add(base, os.listdir(ROOT / base), is_text, is_video)
            except FileNotFoundError:
                continue
    return text, videos


def _sources(catalog):
    # Only parser/schema changes invalidate every document. Game logic files
    # contribute video citations, but do not enter the full-text corpus.
    schema = hashlib.sha256(VERSION.encode() + Path(__file__).read_bytes()
                            + Path(catalog.__file__).read_bytes()).hexdigest()
    text, videos = _source_names(catalog.VIDEO_PATTERNS)
    text.add(GAME.relative_to(ROOT).as_posix())
    files = {}
    base = os.fspath(ROOT) + os.sep
    for path in sorted(text | videos):
        stat = os.stat(base + path)
        files[path] = dict(size=stat.st_size,modified=stat.st_mtime_ns,
            identity=stat.st_ino,created=stat.st_ctime_ns,text=path in text,video=path in videos)
    def revision(sources):
        return hashlib.sha256((schema + json.dumps(sources,ensure_ascii=False)).encode()).hexdigest()
    # Keep citation-only edits visible in the decision revision without evicting
    # text hits for unchanged guide lines.
    corpus = {path:stamp for path,stamp in files.items() if stamp["text"]}
    return revision(files), revision(corpus), schema, files


_watch = _snapshot = None


@atexit.register
def _forget_snapshot():
    global _watch, _snapshot
    if _watch:
        _watch.close()
    _watch = _snapshot = None


def _checked_sources(catalog, rebuild, manifest_key):
    """Reuse only an unchanged input inventory under LOCK, never a choice or search answer."""
    global _watch, _snapshot
    if os.name != "nt":
        return _sources(catalog)
    from ._handoff import SourceWatch
    key = (ROOT, GAME, DB, VERSION, tuple(TEXT_PATTERNS), tuple(catalog.VIDEO_PATTERNS),
           catalog.__file__, __file__)
    if (not rebuild and _snapshot and _snapshot[0] == key and _snapshot[1] > time.monotonic()
            and _snapshot[2][0] == manifest_key and _watch.unchanged()):
        return _snapshot[2]
    _forget_snapshot()
    # Arm every source directory *before* reading the inventory. A change
    # during a scan also invalidates that snapshot. Never watch logs or saves.
    directories = {(ROOT / base.removesuffix("/**"), base.endswith("/**"))
                   for base, _, _ in _patterns(key[4], key[5])}
    directories.update((p.parent, False) for p in (GAME, Path(__file__), Path(catalog.__file__)))
    _watch = SourceWatch(directories)
    result = _sources(catalog)
    if _watch.unchanged():
        _snapshot = (key, time.monotonic() + 60, result)
    else:
        _forget_snapshot()
    return result


def _refresh_text(db, files, changed, spans):
    """Row ids for each file form one interval. Removing a note never scans the entire FTS table."""
    for path in changed:
        if path in spans:
            first,last,_ = spans.pop(path)
            db.execute("DELETE FROM passages WHERE rowid BETWEEN ? AND ?", (first,last))
    next_id = db.execute("SELECT coalesce(max(rowid),0)+1 FROM passages").fetchone()[0]
    for path in sorted(changed):
        if path not in files or not files[path]["text"]:
            continue
        counts = Counter()
        first = next_id
        for row in indexed([ROOT/path]):
            db.execute("INSERT INTO passages(rowid,path,kind,title,section,first,last,body,label,tokens)"
                       " VALUES (?,?,?,?,?,?,?,?,?,?)", (next_id,*row))
            counts[row[1]] += 1
            next_id += 1
        if counts:
            spans[path] = (first,next_id-1,dict(counts))
    totals = Counter()
    for _,_,counts in spans.values():
        totals.update(counts)
    return dict(sorted(totals.items()))


def prepare(rebuild=False):
    from . import catalog
    DB.parent.mkdir(parents=True,exist_ok=True)
    with LOCK, closing(sqlite3.connect(DB, timeout=90)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS manifest (key TEXT PRIMARY KEY, value TEXT)")
        db.execute("BEGIN IMMEDIATE")
        current = db.execute("SELECT key,value FROM manifest").fetchone()
        key,text_key,schema,files = _checked_sources(catalog, rebuild, current and current[0])
        if current and current[0] == key and not rebuild:
            return json.loads(current[1])
        if not db.execute("SELECT sqlite_compileoption_used('ENABLE_FTS5')").fetchone()[0]:
            raise ValueError("此 Python 的 SQLite 没有 FTS5。请使用带 FTS5 的 Python 3.11 或更新版本。")
        db.execute("CREATE TABLE IF NOT EXISTS guide_inputs (key TEXT PRIMARY KEY,schema_id,files,spans)")
        old = current and db.execute("SELECT files,spans FROM guide_inputs WHERE key=? AND schema_id=?",
                                     (current[0],schema)).fetchone()
        full = rebuild or not old
        previous,spans = ({},{}) if full else map(json.loads,old)
        changed = {path for path in previous.keys() | files.keys() if previous.get(path) != files.get(path)}
        if full:
            db.execute("DROP TABLE IF EXISTS passages")
            db.execute("""CREATE VIRTUAL TABLE passages USING fts5(
                path UNINDEXED,kind UNINDEXED,title UNINDEXED,section UNINDEXED,
                first UNINDEXED,last UNINDEXED,body UNINDEXED,label,tokens,detail=full)""")
        counts = _refresh_text(db,files,changed,spans)
        if full:
            # A full import creates many FTS segments. Merge once while offline.
            db.execute("INSERT INTO passages(passages) VALUES ('optimize')")
        paths = [ROOT/p for p in files if files[p]["text"]]
        added = [ROOT/p for p in sorted(changed) if p in files and files[p]["video"]]
        removed = [p for p in changed if p in previous and previous[p]["video"]]
        stats = catalog.build(db,ROOT,added) if full else catalog.refresh(db,ROOT,added,removed)
        info = dict(documents=len(paths),passages=sum(counts.values()),counts=counts,
                    notes=sum(p.parent.name=="sources" for p in paths),version=key[:10],
                    text_version=text_key[:10],**stats)
        # Commit passages, source ranges, video metadata and revision as a unit.
        db.execute("DELETE FROM guide_inputs")
        db.execute("INSERT INTO guide_inputs VALUES (?,?,?,?)", (key,schema,json.dumps(files),json.dumps(spans)))
        db.execute("DELETE FROM manifest")
        db.execute("INSERT INTO manifest VALUES (?,?)", (key,json.dumps(info)))
        return info


def window(text, tokens, limit=380):
    if len(text) <= limit:
        return text
    first = re.search("|".join(map(re.escape,tokens)),text,re.I) if tokens else None
    left = max(0,(first.start() if first else 0) - limit//4)
    left = min(len(text)-limit,left)
    return ("…" if left else "") + text[left:left+limit] + ("…" if left+limit<len(text) else "")


def source(path, kind, title, section, first, last, body, tokens=(),limit=380):
    code = BV.search(Path(path).stem)
    return dict(path=path,kind=kind,title=title,section=section,first=first,last=last,
                excerpt=window(body.strip(),tokens,limit),
                video=("https://www.bilibili.com/video/"+code[0]+"/") if code else "")


def _query(question):
    normal = norm(question)
    query = NOISE.sub(" ",normal)
    return normal, query, tuple(dict.fromkeys(terms(query)))[:52]


def _read_passages(path, tokens):
    if not tokens:
        return ()
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=60)) as db:
        db.execute("PRAGMA mmap_size=134217728")
        # Tokens contain only CJK bigrams or ASCII letters and digits.
        # With positions in the index, bm25 needs no retokenization. Fetch long
        # bodies only for finalists. Include every tie at the boundary before
        # applying the same path/line/section ordering as the full scan.
        rows = db.execute("""WITH ranked AS (
                SELECT rowid,bm25(passages,0,0,0,0,0,0,0,1.3,1) AS score
                FROM passages WHERE passages MATCH ? LIMIT -1
            ), cutoff AS (SELECT score FROM ranked ORDER BY score LIMIT 1 OFFSET 129)
            SELECT path,kind,title,section,first,last,body,ranked.score
            FROM ranked JOIN passages p ON p.rowid=ranked.rowid
            WHERE ranked.score <= COALESCE((SELECT score FROM cutoff),0)
            ORDER BY 8,path,first,section,ranked.rowid LIMIT 130""",
            (" OR ".join('"'+t+'"' for t in tokens),)).fetchall()
    return tuple(rows)


@lru_cache(maxsize=96)
def _passages(path, revision, tokens):
    """Only FTS candidates depend on index version and words alone. Never cache a run here."""
    return _read_passages(path, tokens)


@lru_cache(maxsize=2048)
def _normalized_passage(title, section, body):
    """Cache only the static text. Rerank with the current inventory on every search."""
    return norm(body), norm(title+" "+section), norm(title)


def search(question, context, k=6, *, revision=None):
    normal, query, tokens = _query(question)
    if not tokens:
        return []
    if revision is None:
        # Standalone callers may use an index built by another process.
        rows = _read_passages(DB,tokens)
    else:
        rows = _passages(DB,revision,tokens)
    ranked = []
    inventory = [norm(item).removesuffix(":2") for key in ("operators","parts","relics")
                 for item in context.get(key,[])]
    words = [w for w in WORDS.findall(query) if len(w)>=3]
    squad = context.get("squad","").removesuffix("分队")
    floor = context.get("floor")
    ending = context.get("ending")
    by_kind = {"数据":1.2,"手册":1.21,"专题":1.14,"笔记":1,"关卡":1.05,"配置":0.78,"工具":1.0}
    specific = [t for t in tokens if t not in {"一层","二层","三层","四层","五层","六层","文明","明开","开化","多边","边贸","贸易","分队","结局","层的","黑流","树海","攻略"}]
    for path,kind,title,section,a,b,body,raw in rows:
        content, label, normalized_title = _normalized_passage(title, section, body)
        whole = label+" "+content
        hits = sum(t in whole for t in specific)
        body_hits = sum(t in content for t in specific)
        exact = kind=="数据" and len(title)>=2 and normalized_title in normal
        targeted = body_hits>=1 and sum(t in label for t in specific)>=3
        if specific and not (exact or targeted) and (not hits or hits / len(specific) < .35 or
                         (len(specific)>3 and body_hits < 2)):
            continue
        if kind == "配置" and hits < min(2,len(specific)):
            continue
        score = -raw * by_kind[kind] * (1+hits/max(1,len(tokens)))
        if squad:
            score *= 1.62 if squad in label else 1.2 if squad in content else 0.65 if any(
                x in label for x in ("文明开化","多边贸易")) else 1
        if floor and "一二三四五六七"[floor-1]+"层" in whole:
            score *= 1.3
        if ending and ("结局"+ending.lower() in whole or "一二三四"[("I","II","III","IV").index(ending)]+"结局" in whole):
            score *= 1.2
        if kind=="数据" and normalized_title in normal:
            score *= 2.4
        if any(item in whole for item in inventory):
            score *= 1.22
        if normalized_title in normal or any(w in whole for w in words):
            score *= 1.25
        ranked.append((score, (path,kind,title,section,a,b,body)))
    result, seen, counts = [], set(), Counter()
    for _,row in sorted(ranked,key=lambda pair: -pair[0]):
        if counts[row[0]] >= 2:
            continue
        hit = source(*row,tokens)
        tag = re.sub(r"\W","",hit["excerpt"])[:70]
        if not tag or tag in seen or counts[hit["path"]] >= 2:
            continue
        seen.add(tag)
        counts[hit["path"]]+=1
        result.append(hit)
        if len(result)==k:
            break
    return result
