#!/usr/bin/env python3
"""STELLA SORA ILLUSTRATION VIEWER 収集スクリプト (v3)

- 情報源: Danbooru(認証不要) / Bluesky(公開API。BSKY_HANDLE+BSKY_APP_PASSWORD があれば認証して使用)
          / Gelbooru(GELBOORU_API_KEY+GELBOORU_USER_ID がある場合のみ)
- 状態はSQLite(data/posts.db)に「生の取得結果」で保存し、キャラクター分類・重複統合は
  毎回 characters.json から再計算する(名前を追加すると過去分にも反映される)。
- 画像URLは thumb(一覧用) / full(拡大用) に分け、可能なら到達確認の結果も保存する。
"""
import datetime as dt
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", os.path.join(ROOT, "data"))
UA = {"User-Agent": "StellaSoraViewer/3.0 (fan gallery; github.com/<owner>/stella-viewer)"}
SLEEP = float(os.environ.get("REQUEST_SLEEP", "0.35"))
BSKY_PUBLIC = "https://public.api.bsky.app/xrpc/"
BSKY_PDS = "https://bsky.social/xrpc/"
DANBOORU = "https://danbooru.donmai.us"
GELBOORU = "https://gelbooru.com/index.php"
BLOCKED_LABELS = {"porn", "sexual", "nudity", "graphic-media"}
TAG_SUFFIX = "_(stella_sora)"
SOURCE_PRIORITY = {"Danbooru": 0, "Gelbooru": 1, "Bluesky": 2}
OFFICIAL_BSKY = {h.strip().lower() for h in os.environ.get("OFFICIAL_BSKY_HANDLES", "").split(",") if h.strip()}
IMG_CHECK_LIMIT = int(os.environ.get("IMG_CHECK_LIMIT", "120"))
IMG_RECHECK_SECONDS = 24 * 3600


# ---------------------------------------------------------------- HTTP
def http_json(url, headers=None, data=None, retries=3):
    last = None
    for attempt in range(retries):
        body = json.dumps(data).encode() if data is not None else None
        hdr = {**UA, **(headers or {})}
        if body is not None:
            hdr["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=body, headers=hdr)
        time.sleep(SLEEP)
        try:
            with urllib.request.urlopen(req, timeout=35) as res:
                return json.load(res)
        except urllib.error.HTTPError as exc:
            detail = exc.read(300).decode("utf-8", "replace")
            last = RuntimeError(f"HTTP {exc.code} {url.split('?')[0]}: {detail}")
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                time.sleep(2 * (attempt + 1) ** 2 * (1 if SLEEP else 0))
                continue
            raise last from exc
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = RuntimeError(f"{type(exc).__name__} {url.split('?')[0]}: {exc}")
            if attempt < retries - 1:
                time.sleep(2 * (attempt + 1) * (1 if SLEEP else 0))
                continue
            raise last from exc
    raise last


def check_image(url):
    """画像URLに実際にアクセスして状態を返す(HTTPコード。通信失敗は0)。
    注意: サーバー側からの確認であり、ブラウザのReferer条件までは再現できない。"""
    req = urllib.request.Request(url, headers={**UA, "Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as res:
            ctype = (res.headers.get("Content-Type") or "").lower()
            return res.status if ctype.startswith("image/") or "octet-stream" in ctype else 415
    except urllib.error.HTTPError as exc:
        return exc.code
    except Exception:
        return 0


def clean_url(value):
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("//"):
        value = "https:" + value
    if value.startswith("http://"):
        value = "https://" + value[7:]
    return value if value.startswith("https://") else None


def uniq(items):
    out = []
    for item in items:
        if item and item not in out:
            out.append(item)
    return out


# ---------------------------------------------------------------- キャラクター
def norm_ja(text):
    return unicodedata.normalize("NFKC", text or "")


def norm_en(text):
    text = unicodedata.normalize("NFKC", text or "").lower()
    return re.sub(r"[\s_\-]+", " ", text).strip()


class Characters:
    def __init__(self, path, discovered_path):
        with open(path, encoding="utf-8") as f:
            self.items = {c["id"]: c for c in json.load(f)["characters"]}
        self.discovered_path = discovered_path
        self.discovered = {"pending": {}, "alias": {}}
        if os.path.exists(discovered_path):
            with open(discovered_path, encoding="utf-8") as f:
                self.discovered.update(json.load(f))
        self.en = {}
        for cid, c in self.items.items():
            for name in c.get("en", []):
                self.en[norm_en(name)] = cid
        for alias, cid in self.discovered["alias"].items():
            if cid in self.items:
                self.en[alias] = cid
        self.ja_terms = []
        for cid, c in self.items.items():
            for name in [c["ja"]] + c.get("ja_alias", []):
                name = norm_ja(name)
                rx = re.compile(r"(?<![ァ-ヶー])" + re.escape(name) + r"(?![ァ-ヶー])")
                self.ja_terms.append((rx, cid))
        self.en_terms = []
        for cid, c in self.items.items():
            if c.get("ambiguous"):
                continue
            for name in c.get("en", []):
                if len(name) >= 4:
                    rx = re.compile(r"(?<![A-Za-z])" + re.escape(name) + r"(?![A-Za-z])", re.I)
                    self.en_terms.append((rx, cid))

    def resolve_tag(self, base):
        """Danbooru/Gelbooruのキャラタグ(接尾辞除去後)からIDを返す。未知なら pending ID を作る。"""
        key = norm_en(base.split("_(")[0])
        if key in self.en:
            return self.en[key]
        pid = "tag:" + key.replace(" ", "_")
        self.discovered["pending"].setdefault(pid, {"tag": key, "ja": None, "ja_source": None})
        return pid

    def classify(self, ctags, text):
        found = {}
        for base in ctags:
            found[self.resolve_tag(base)] = 1.0
        t = norm_ja(text)
        for rx, cid in self.ja_terms:
            if rx.search(t):
                conf = 0.6 if self.items[cid].get("ambiguous") else 0.8
                found[cid] = max(found.get(cid, 0), conf)
        for rx, cid in self.en_terms:
            if rx.search(t):
                found[cid] = max(found.get(cid, 0), 0.6)
        return found

    def ja_name(self, cid):
        if cid in self.items:
            return self.items[cid]["ja"]
        return (self.discovered["pending"].get(cid) or {}).get("ja")

    def save(self):
        tmp = self.discovered_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.discovered, f, ensure_ascii=False, indent=1, sort_keys=True)
        os.replace(tmp, self.discovered_path)

    def attach_japanese(self, tag_base, japanese, source):
        """Danbooru Wiki等で見つかった日本語名を反映。既存キャラと同名なら別名として統合する。"""
        key = norm_en(tag_base.split("_(")[0])
        if key in self.en:
            return
        japanese = norm_ja(japanese)
        for cid, c in self.items.items():
            if japanese in [norm_ja(c["ja"])] + [norm_ja(x) for x in c.get("ja_alias", [])]:
                self.discovered["alias"][key] = cid
                self.en[key] = cid
                return
        pid = "tag:" + key.replace(" ", "_")
        entry = self.discovered["pending"].setdefault(pid, {"tag": key, "ja": None, "ja_source": None})
        if not entry.get("ja"):
            entry["ja"], entry["ja_source"] = japanese, source


# ---------------------------------------------------------------- 取得: Danbooru
def danbooru_posts(max_pages):
    ratings = os.environ.get("DANBOORU_RATING", "g")
    for page in range(1, max_pages + 1):
        q = urllib.parse.urlencode({"tags": f"stella_sora rating:{ratings}", "limit": 200, "page": page})
        rows = http_json(f"{DANBOORU}/posts.json?{q}")
        for post in rows:
            key = f"d{post.get('id')}"
            if post.get("is_deleted") or post.get("is_banned") or post.get("rating") not in list(ratings):
                yield key, None, "削除/非公開/レーティング"
                continue
            full = uniq([clean_url(post.get("file_url")), clean_url(post.get("large_file_url"))])
            thumb = uniq([clean_url(post.get("large_file_url")), clean_url(post.get("file_url")),
                          clean_url(post.get("preview_file_url"))])
            if not thumb:
                yield key, None, "画像URLなし(匿名では取得不可)"
                continue
            tags = (post.get("tag_string") or "").split()
            ctags = [t[:-len(TAG_SUFFIX)] for t in (post.get("tag_string_character") or "").split()
                     if t.endswith(TAG_SUFFIX)]
            yield key, {
                "v": 2, "id": key, "src": "Danbooru", "url": f"{DANBOORU}/posts/{post.get('id')}",
                "th": thumb, "fu": full or thumb,
                "author": (post.get("tag_string_artist") or "").replace("_", " ").strip() or "不明",
                "date": post.get("created_at") or "", "text": "", "ctags": ctags,
                "orig": clean_url(post.get("source")) or "", "score": int(post.get("score") or 0),
                "official": "official_art" in tags,
            }, None
        if len(rows) < 200:
            break


def danbooru_discover(chars):
    """Danbooruのキャラクタータグ(category=4)を列挙し、未知のキャラを pending に登録する。"""
    q = urllib.parse.urlencode({"search[name_matches]": "*" + TAG_SUFFIX, "search[category]": 4,
                                "search[order]": "count", "limit": 1000})
    for row in http_json(f"{DANBOORU}/tags.json?{q}"):
        name = row.get("name") or ""
        if name.endswith(TAG_SUFFIX) and (row.get("post_count") or 0) > 0:
            chars.resolve_tag(name[:-len(TAG_SUFFIX)])


def danbooru_japanese_names(chars):
    q = urllib.parse.urlencode({"search[title]": "*" + TAG_SUFFIX, "only": "title,other_names", "limit": 1000})
    for row in http_json(f"{DANBOORU}/wiki_pages.json?{q}"):
        title = row.get("title") or ""
        if not title.endswith(TAG_SUFFIX):
            continue
        ja = next((n for n in (row.get("other_names") or []) if re.search(r"[぀-ヿ一-鿿]", n)), None)
        if ja:
            chars.attach_japanese(title[:-len(TAG_SUFFIX)], ja, "Danbooru Wiki別名(コミュニティ編集・未公式確認)")


# ---------------------------------------------------------------- 取得: Gelbooru (キー必須)
def gelbooru_posts(max_pages):
    key, uid = os.environ.get("GELBOORU_API_KEY"), os.environ.get("GELBOORU_USER_ID")
    if not (key and uid):
        raise SkipSource("GELBOORU_API_KEY / GELBOORU_USER_ID が未設定のためスキップ")
    for page in range(max_pages):
        q = urllib.parse.urlencode({"page": "dapi", "s": "post", "q": "index", "json": 1, "limit": 100,
                                    "pid": page, "tags": "stella_sora rating:general",
                                    "api_key": key, "user_id": uid})
        rows = (http_json(f"{GELBOORU}?{q}").get("post")) or []
        for post in rows:
            pid = f"g{post.get('id')}"
            full = uniq([clean_url(post.get("file_url")), clean_url(post.get("sample_url"))])
            thumb = uniq([clean_url(post.get("sample_url")), clean_url(post.get("file_url")),
                          clean_url(post.get("preview_url"))])
            if post.get("rating") != "general" or not thumb:
                yield pid, None, "レーティング/画像URL"
                continue
            tags = (post.get("tags") or "").split()
            yield pid, {
                "v": 2, "id": pid, "src": "Gelbooru", "url": f"https://gelbooru.com/index.php?page=post&s=view&id={post.get('id')}",
                "th": thumb, "fu": full or thumb, "author": post.get("owner") or "不明",
                "date": post.get("created_at") or "", "text": "",
                "ctags": [t[:-len(TAG_SUFFIX)] for t in tags if t.endswith(TAG_SUFFIX)],
                "orig": clean_url(post.get("source")) or "", "score": int(post.get("score") or 0),
                "official": "official_art" in tags,
            }, None
        if len(rows) < 100:
            break


class SkipSource(Exception):
    pass


# ---------------------------------------------------------------- 取得: Bluesky
class Bsky:
    def __init__(self):
        self.base, self.headers = BSKY_PUBLIC, {}
        handle, pw = os.environ.get("BSKY_HANDLE"), os.environ.get("BSKY_APP_PASSWORD")
        self.authed = False
        if handle and pw:
            res = http_json(BSKY_PDS + "com.atproto.server.createSession",
                            data={"identifier": handle, "password": pw})
            self.base, self.headers = BSKY_PDS, {"Authorization": "Bearer " + res["accessJwt"]}
            self.authed = True

    def get(self, method, params):
        return http_json(self.base + method + "?" + urllib.parse.urlencode(params, doseq=True), self.headers)


def bsky_images(post):
    embed = post.get("embed") or {}
    images = embed.get("images") or (embed.get("media") or {}).get("images") or []
    thumbs = [clean_url(i.get("thumb")) for i in images]
    fulls = [clean_url(i.get("fullsize")) for i in images]
    alts = " ".join(i.get("alt") or "" for i in images)
    return uniq(thumbs + fulls), uniq(fulls + thumbs), alts


def bsky_record(post):
    labels = (post.get("labels") or []) + ((post.get("author") or {}).get("labels") or [])
    if any((l.get("val") or "").lower() in BLOCKED_LABELS for l in labels):
        return None
    th, fu, alts = bsky_images(post)
    if not th:
        return None
    rec = post.get("record") or {}
    author = post.get("author") or {}
    handle = author.get("handle") or "unknown"
    uri = post.get("uri")
    return {
        "v": 2, "id": uri, "src": "Bluesky", "url": f"https://bsky.app/profile/{handle}/post/{uri.rsplit('/', 1)[-1]}",
        "th": th, "fu": fu, "author": author.get("displayName") or handle,
        "date": rec.get("createdAt") or post.get("indexedAt") or "",
        "text": ((rec.get("text") or "") + " " + alts).strip(), "ctags": [], "orig": "",
        "score": int(post.get("likeCount") or 0),
        "official": handle.lower() in OFFICIAL_BSKY,
    }


def bluesky_posts(db, chars, first_run):
    api = Bsky()
    seen = set()
    base_terms = ["ステラソラ", '"Stella Sora"', "#StellaSora", "#ステラソラ"]
    per_char = [f"ステラソラ {c['ja']}" for c in chars.items.values()] if os.environ.get("BSKY_PER_CHAR", "1") == "1" else []
    plan = [(t, 5 if first_run else 3) for t in base_terms] + [(t, 1) for t in per_char]
    for term, pages in plan:
        cursor = None
        for _ in range(pages):
            params = {"q": term, "limit": 100, "sort": "latest"}
            if cursor:
                params["cursor"] = cursor
            res = api.get("app.bsky.feed.searchPosts", params)
            for post in res.get("posts", []):
                uri = post.get("uri")
                if not uri or uri in seen:
                    continue
                seen.add(uri)
                rec = bsky_record(post)
                yield uri, rec, None if rec else "画像なし/ラベル"
            cursor = res.get("cursor")
            if not cursor or not res.get("posts"):
                break
    # 既存投稿の削除・非公開チェック(検索で見つからなかったものだけ)
    old = [r[0] for r in db.execute("SELECT id FROM posts WHERE id LIKE 'at:%'") if r[0] not in seen]
    for i in range(0, len(old), 25):
        batch = old[i:i + 25]
        res = api.get("app.bsky.feed.getPosts", {"uris": batch})
        live = {p.get("uri"): p for p in res.get("posts", [])}
        for uri in batch:
            rec = bsky_record(live[uri]) if uri in live else None
            yield uri, rec, None if rec else "削除/非公開"


# ---------------------------------------------------------------- 統合・出力
def canon_keys(*urls):
    keys = set()
    for u in urls:
        if not u:
            continue
        m = re.search(r"bsky\.app/profile/[^/]+/post/([A-Za-z0-9]+)", u)
        if m:
            keys.add("bsky:" + m.group(1))
        m = re.search(r"(?:twitter|x)\.com/[^/]+/status/(\d+)", u)
        if m:
            keys.add("x:" + m.group(1))
        m = re.search(r"pixiv\.net/(?:\w+/)?artworks/(\d+)|illust_id=(\d+)", u)
        if m:
            keys.add("pixiv:" + (m.group(1) or m.group(2)))
    return keys


def migrate(raw):
    """v1(旧collect.py)の行をv2形式に変換。旧データの英語キャラ名は ctags として再分類に使う。"""
    if raw.get("v") == 2:
        return raw
    imgs = raw.get("imgs") or ([raw["img"]] if raw.get("img") else [])
    out = dict(raw)
    out.update({"v": 2, "th": imgs, "fu": imgs, "ctags": list(raw.get("chars") or []) if raw.get("src") != "Bluesky" else [],
                "text": raw.get("text") or ""})
    return out


def merge_group(group):
    group.sort(key=lambda p: (SOURCE_PRIORITY.get(p["src"], 9), p["date"] or ""))
    main = dict(group[0])
    main["srcs"] = [{"src": p["src"], "url": p["url"]} for p in group]
    main["th"] = uniq([u for p in group for u in p["th"]])
    main["fu"] = uniq([u for p in group for u in p["fu"]])
    main["score"] = max(p.get("score", 0) for p in group)
    main["official"] = any(p.get("official") for p in group)
    conf = {}
    for p in group:
        for cid, v in p["conf"].items():
            conf[cid] = max(conf.get(cid, 0), v)
    main["conf"] = conf
    main["merged"] = [p["id"] for p in group[1:]]
    return main


def build_posts(rows, chars, chk):
    posts = []
    for pid, fetched, data in rows:
        raw = migrate(json.loads(data))
        raw.setdefault("id", pid)
        if not raw.get("th"):  # 画像URLを持たない旧データは表示対象外
            continue
        raw["fetched"] = fetched
        raw["conf"] = chars.classify(raw.get("ctags") or [], raw.get("text") or "")
        posts.append(raw)
    # union-find で同一作品を統合
    parent = list(range(len(posts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner = {}
    for i, p in enumerate(posts):
        for k in canon_keys(p["url"], p.get("orig")):
            if k in owner:
                parent[find(i)] = find(owner[k])
            else:
                owner[k] = i
    groups = {}
    for i, p in enumerate(posts):
        groups.setdefault(find(i), []).append(p)
    out = []
    for group in groups.values():
        p = merge_group(group) if len(group) > 1 else {**group[0], "srcs": [{"src": group[0]["src"], "url": group[0]["url"]}], "merged": []}
        # 到達確認済みで失敗したURLは後ろへ回す
        rank = lambda u: 0 if chk.get(u) and chk[u] < 400 else (2 if chk.get(u) is not None else 1)
        p["th"] = sorted(p["th"], key=rank)
        p["fu"] = sorted(p["fu"], key=rank)
        p["img_status"] = chk.get(p["th"][0])
        p["chars"] = [c for c, _ in sorted(p["conf"].items(), key=lambda kv: -kv[1])]
        p["img"] = p["fu"][0]
        p["text"] = (p.get("text") or "")[:300]
        p.pop("ctags", None)
        p.pop("v", None)
        out.append(p)
    out.sort(key=lambda p: p.get("date") or "", reverse=True)
    return out


def run_image_checks(db, now_ts):
    """未確認(または失敗から1日経過)の一覧用URLを確認し data/image_status を更新する。"""
    db.execute("CREATE TABLE IF NOT EXISTS imgchk (url TEXT PRIMARY KEY, status INTEGER, at REAL)")
    todo = []
    for (data,) in db.execute("SELECT data FROM posts"):
        p = migrate(json.loads(data))
        for u in (p.get("th") or [])[:2]:
            row = db.execute("SELECT status, at FROM imgchk WHERE url=?", (u,)).fetchone()
            if row is None or (row[0] >= 400 or row[0] == 0) and now_ts - row[1] > IMG_RECHECK_SECONDS:
                todo.append(u)
    for url in todo[:IMG_CHECK_LIMIT]:
        db.execute("INSERT OR REPLACE INTO imgchk VALUES(?,?,?)", (url, check_image(url), now_ts))
    db.commit()
    return len(todo[:IMG_CHECK_LIMIT]), max(0, len(todo) - IMG_CHECK_LIMIT)


def main():
    os.makedirs(DATA_DIR, exist_ok=True)
    chars = Characters(os.path.join(DATA_DIR, "characters.json"), os.path.join(DATA_DIR, "characters_discovered.json"))
    db = sqlite3.connect(os.path.join(DATA_DIR, "posts.db"))
    db.execute("CREATE TABLE IF NOT EXISTS posts (id TEXT PRIMARY KEY, data TEXT NOT NULL, fetched TEXT NOT NULL)")
    first_run = db.execute("SELECT COUNT(*) FROM posts").fetchone()[0] == 0
    now = dt.datetime.now(dt.timezone.utc)
    now_iso = now.isoformat()
    errors, status = [], {}

    sources = [
        ("Danbooru", lambda: danbooru_posts(10 if first_run else 3)),
        ("Gelbooru", lambda: gelbooru_posts(5 if first_run else 2)),
        ("Bluesky", lambda: bluesky_posts(db, chars, first_run)),
    ]
    for name, collector in sources:
        saved = removed = 0
        reasons = {}
        try:
            for pid, rec, why in collector():
                if rec:
                    db.execute("INSERT OR REPLACE INTO posts VALUES(?,?,?)", (pid, json.dumps(rec, ensure_ascii=False), now_iso))
                    saved += 1
                else:
                    db.execute("DELETE FROM posts WHERE id=?", (pid,))
                    removed += 1
                    reasons[why] = reasons.get(why, 0) + 1
            db.commit()
            status[name] = {"ok": True, "saved": saved, "skipped": removed, "skip_reasons": reasons}
        except SkipSource as exc:
            db.rollback()
            status[name] = {"ok": None, "note": str(exc)}
        except Exception as exc:  # 1つの情報源が落ちても他は続行
            db.rollback()
            msg = f"{name}: {type(exc).__name__}: {exc}"
            errors.append(msg)
            status[name] = {"ok": False, "error": msg}
            print(msg, file=sys.stderr)

    for label, fn in (("Danbooruキャラ検出", lambda: danbooru_discover(chars)),
                      ("日本語名取得", lambda: danbooru_japanese_names(chars))):
        try:
            fn()
        except Exception as exc:
            errors.append(f"{label}: {type(exc).__name__}: {exc}")
            print(errors[-1], file=sys.stderr)

    checked = pending = 0
    if os.environ.get("CHECK_IMAGES", "1") == "1":
        try:
            checked, pending = run_image_checks(db, now.timestamp())
        except Exception as exc:
            errors.append(f"画像確認: {type(exc).__name__}: {exc}")
    db.execute("CREATE TABLE IF NOT EXISTS imgchk (url TEXT PRIMARY KEY, status INTEGER, at REAL)")
    chk = {u: s for u, s in db.execute("SELECT url, status FROM imgchk")}

    rows = list(db.execute("SELECT id, fetched, data FROM posts"))
    posts = build_posts(rows, chars, chk)
    counts = {}
    for p in posts:
        for cid in p["chars"]:
            counts[cid] = counts.get(cid, 0) + 1
    char_list = [{"id": cid, "ja": c["ja"], "count": counts.get(cid, 0)} for cid, c in chars.items.items()]
    char_list += [{"id": cid, "ja": e.get("ja"), "count": counts[cid]}
                  for cid, e in chars.discovered["pending"].items() if counts.get(cid)]
    known = {x["id"] for x in char_list}
    for p in posts:  # 一覧に存在しないIDが残らないようにする
        p["chars"] = [c for c in p["chars"] if c in known]

    output = {"updated": now_iso, "errors": errors, "sources": status,
              "image_check": {"checked_this_run": checked, "remaining": pending},
              "characters": char_list, "posts": posts}
    tmp = os.path.join(DATA_DIR, "posts.json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, os.path.join(DATA_DIR, "posts.json"))
    chars.save()
    db.close()

    print(f"{len(posts)} 件 / キャラ {len(char_list)} / 画像確認 {checked}件")
    for name, st in status.items():
        print(" ", name, st)
    # 全ての情報源が失敗した場合のみ失敗終了(Actionsで気づけるように)
    return 1 if status and all(s.get("ok") is False for s in status.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
