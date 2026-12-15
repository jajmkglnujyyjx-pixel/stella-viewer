import datetime as dt
import json
import os
import re
import sqlite3
import time
import urllib.error
import urllib.parse
import urllib.request

# 日本語名は確認できたものだけ登録。未確認名を推測で補わない。
SEED = """Allie Amber:コハク Ann Canace Caramel Chaton:シャトン Chitose:チトセ
Chixia:チーシア Coronis:クルニス Cosette Donna:トーナ Eleanor
Firefly:ホタル Firenze:フィレン Flora Freesia:フリージア Fuyuka:フユカ
Gerie Iris Jinglin:ジンリン Kaede:カエデ Karin:カリン Kasimira
Laru:ラール Leafia Minova:ミネルバ Mistique:ミスティ Nanoha:ナノハ
Nazuka:ナツカ Nazuna:ナズナ Noya Otoha:オトハ Ridge Shia:シア
Shimiao Sparkla:スパクル Teresa:テレサ Tilia:ティリア Willow:ウィロー
Wraith:レイス ユンショ ニュクス ダリシア マイナ オーロラ イオリ エリー
セイナ ヴェルジュ ヴェルナー ベアトリス ポーシア カナタ ブロッチ グレイ"""
chars = {name: jp for name, _, jp in (item.partition(":") for item in SEED.split())}

UA = {"User-Agent": "StellaSoraViewer/2.0 (fan gallery; contact: repository owner)"}
BSKY_API = "https://public.api.bsky.app/xrpc/"
DANBOORU_API = "https://danbooru.donmai.us"
BLOCKED_LABELS = {"porn", "sexual", "nudity", "graphic-media"}
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def get_json(url, headers=None):
    request = urllib.request.Request(url, headers={**UA, **(headers or {})})
    time.sleep(0.35)
    try:
        with urllib.request.urlopen(request, timeout=35) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read(500).decode("utf-8", "replace")
        raise RuntimeError(f"HTTP {exc.code} for {url}: {detail}") from exc


def clean_url(value):
    if not isinstance(value, str) or not value:
        return None
    if value.startswith("//"):
        value = "https:" + value
    if value.startswith("http://"):
        value = "https://" + value[len("http://"):]
    return value if value.startswith("https://") else None


def match(text):
    text = (text or "").replace("_", " ")
    found = []
    for english, japanese in chars.items():
        english_hit = bool(re.search(rf"(?<![a-z]){re.escape(english)}(?![a-z])", text, re.I)) if english.isascii() else False
        jp = japanese or (english if not english.isascii() else "")
        japanese_hit = bool(re.search(rf"(?<![ァ-ヶー]){re.escape(jp)}(?![ァ-ヶー])", text)) if jp else False
        if english_hit or japanese_hit:
            found.append(english)
    return found


def danbooru():
    for page in range(1, 6):
        url = f"{DANBOORU_API}/posts.json?tags=stella_sora&limit=200&page={page}"
        rows = get_json(url)
        for post in rows:
            post_id = post.get("id")
            key = f"d{post_id}"
            if (
                post.get("rating") != "g"
                or post.get("is_deleted")
                or post.get("is_banned")
            ):
                yield key, None
                continue

            tag_string = post.get("tag_string") or ""
            character_tags = (post.get("tag_string_character") or "").split()
            found_chars = []
            for tag in character_tags:
                suffix = "_(stella_sora)"
                if not tag.endswith(suffix):
                    continue
                base = tag[:-len(suffix)]
                hits = match(base)
                if not hits:
                    # タグから新しいキャラクターを検出。表示名は未確認のまま保持。
                    key_name = base.split("_(")[0].replace("_", " ").title()
                    chars.setdefault(key_name, "")
                    hits = [key_name]
                found_chars.extend(hits)

            image_urls = []
            for field in ("large_file_url", "file_url", "preview_file_url"):
                candidate = clean_url(post.get(field))
                if candidate and candidate not in image_urls:
                    image_urls.append(candidate)

            if not image_urls:
                yield key, None
                continue

            artist = (post.get("tag_string_artist") or "").replace("_", " ").strip() or "不明"
            created = post.get("created_at") or ""
            data = {
                "url": f"{DANBOORU_API}/posts/{post_id}",
                "img": image_urls[0],
                "imgs": image_urls,
                "author": artist,
                "date": created,
                "text": "",
                "chars": sorted(set(found_chars)),
                "conf": 1.0 if found_chars else 0.0,
                "src": "Danbooru",
                "orig": clean_url(post.get("source")) or "",
                "score": int(post.get("score") or 0),
                "official": "official_art" in tag_string.split(),
            }
            yield key, data
        if len(rows) < 200:
            break


def extract_bsky_images(post):
    embed = post.get("embed") or {}
    images = embed.get("images") or []

    # quote-post + media 形式にも対応
    if not images:
        media = (embed.get("media") or {})
        images = media.get("images") or []

    urls = []
    for item in images:
        for field in ("fullsize", "thumb"):
            url = clean_url(item.get(field))
            if url and url not in urls:
                urls.append(url)
    return urls


def bsky(db):
    # Blueskyの公開読み取りAPIを使用。アプリパスワードは不要。
    seen = set()
    search_terms = ("ステラソラ", '"Stella Sora"', "#StellaSora", "#ステラソラ")

    for query in search_terms:
        cursor = None
        for _ in range(3):  # 1語句につき最大3ページ。API負荷を抑える。
            params = {"q": query, "limit": "100", "sort": "latest"}
            if cursor:
                params["cursor"] = cursor
            url = BSKY_API + "app.bsky.feed.searchPosts?" + urllib.parse.urlencode(params)
            result = get_json(url)
            for post in result.get("posts", []):
                uri = post.get("uri")
                if not uri or uri in seen:
                    continue
                seen.add(uri)

                labels = (post.get("labels") or []) + ((post.get("author") or {}).get("labels") or [])
                if any((label.get("val") or "").lower() in BLOCKED_LABELS for label in labels):
                    yield uri, None
                    continue

                images = extract_bsky_images(post)
                if not images:
                    yield uri, None
                    continue

                record = post.get("record") or {}
                text = record.get("text") or ""
                author = post.get("author") or {}
                handle = author.get("handle") or "unknown"
                rkey = uri.rsplit("/", 1)[-1]
                display_name = author.get("displayName") or handle
                created_at = record.get("createdAt") or post.get("indexedAt") or ""

                yield uri, {
                    "url": f"https://bsky.app/profile/{handle}/post/{rkey}",
                    "img": images[0],
                    "imgs": images,
                    "author": display_name,
                    "date": created_at,
                    "text": text,
                    "chars": match(text),
                    "conf": 0.8 if match(text) else 0.0,
                    "src": "Bluesky",
                    "orig": "",
                    "score": int(post.get("likeCount") or 0),
                    "official": False,
                }

            cursor = result.get("cursor")
            if not cursor or not result.get("posts"):
                break

    # 既存投稿の削除・公開状態変更を確認する
    old_ids = [row[0] for row in db.execute("SELECT id FROM posts WHERE id LIKE 'at:%'")]
    for start in range(0, len(old_ids), 25):
        batch = old_ids[start:start + 25]
        query = urllib.parse.urlencode([("uris", uri) for uri in batch])
        result = get_json(BSKY_API + "app.bsky.feed.getPosts?" + query)
        available = {post.get("uri"): post for post in result.get("posts", [])}
        for uri in batch:
            post = available.get(uri)
            if not post:
                yield uri, None
                continue
            images = extract_bsky_images(post)
            if not images:
                yield uri, None
                continue
            record = post.get("record") or {}
            author = post.get("author") or {}
            handle = author.get("handle") or "unknown"
            labels = (post.get("labels") or []) + (author.get("labels") or [])
            if any((label.get("val") or "").lower() in BLOCKED_LABELS for label in labels):
                yield uri, None
                continue
            text = record.get("text") or ""
            yield uri, {
                "url": f"https://bsky.app/profile/{handle}/post/{uri.rsplit('/', 1)[-1]}",
                "img": images[0], "imgs": images,
                "author": author.get("displayName") or handle,
                "date": record.get("createdAt") or post.get("indexedAt") or "",
                "text": text, "chars": match(text),
                "conf": 0.8 if match(text) else 0.0,
                "src": "Bluesky", "orig": "",
                "score": int(post.get("likeCount") or 0), "official": False,
            }


def import_japanese_names():
    # Danbooruタグ解説に日本語別名がある場合のみ補完する
    query = urllib.parse.urlencode({
        "search[title]": "*_(stella_sora)",
        "only": "title,other_names",
        "limit": "200",
    })
    rows = get_json(f"{DANBOORU_API}/wiki_pages.json?{query}")
    for row in rows:
        title = row.get("title") or ""
        suffix = "_(stella_sora)"
        if not title.endswith(suffix):
            continue
        japanese = next(
            (name for name in (row.get("other_names") or [])
             if re.search(r"[\u3040-\u30ff\u4e00-\u9fff]", name)),
            None,
        )
        if not japanese:
            continue
        base = title[:-len(suffix)].replace("_", " ")
        hits = match(base)
        if not hits:
            hits = [base.title()]
        for key in hits:
            if key in chars and not chars[key]:
                chars[key] = japanese


def main():
    os.makedirs("data", exist_ok=True)
    db = sqlite3.connect("data/posts.db")
    db.execute(
        "CREATE TABLE IF NOT EXISTS posts "
        "(id TEXT PRIMARY KEY, data TEXT NOT NULL, fetched TEXT NOT NULL)"
    )
    now = dt.datetime.now(dt.timezone.utc).isoformat()
    errors = []

    for name, collector in (("Danbooru", danbooru), ("Bluesky", lambda: bsky(db))):
        try:
            for post_id, post_data in collector():
                if post_data:
                    db.execute(
                        "INSERT OR REPLACE INTO posts VALUES(?,?,?)",
                        (post_id, json.dumps(post_data, ensure_ascii=False), now),
                    )
                else:
                    db.execute("DELETE FROM posts WHERE id=?", (post_id,))
            db.commit()
        except Exception as exc:
            db.rollback()
            message = f"{name}: {type(exc).__name__}: {exc}"
            errors.append(message)
            print(message)

    try:
        import_japanese_names()
    except Exception as exc:
        message = f"日本語名取得: {type(exc).__name__}: {exc}"
        errors.append(message)
        print(message)

    posts = [
        {**json.loads(data), "fetched": fetched}
        for data, fetched in db.execute("SELECT data,fetched FROM posts")
    ]

    # Danbooru側のsourceにBluesky投稿URLが記録されている場合は重複表示を抑制
    bluesky_keys = set()
    for post in posts:
        match_url = re.search(
            r"bsky\.app/profile/[^/]+/post/([A-Za-z0-9]+)",
            post.get("orig") or "",
        )
        if match_url:
            bluesky_keys.add(match_url.group(1))
    posts = [
        post for post in posts
        if not (
            post.get("src") == "Bluesky"
            and post.get("url", "").rsplit("/", 1)[-1] in bluesky_keys
        )
    ]

    for post in posts:
        for character in post.get("chars") or []:
            chars.setdefault(character, "")

    output = {
        "updated": now,
        "errors": errors,
        "chars": chars,
        "posts": posts,
    }
    with open("data/posts.json", "w", encoding="utf-8") as file:
        json.dump(output, file, ensure_ascii=False)

    print(f"{len(posts)} 件")
    if errors:
        print("一部の情報源でエラーが発生しました。上のログを確認してください。")
    db.close()


if __name__ == "__main__":
    main()
