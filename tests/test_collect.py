"""collect.py のロジックテスト。
重要: ここで使うAPI応答は「形式を模したテスト用データ」であり、実際に取得した投稿ではない。
実ネットワークでの動作確認はGitHub Actions上の初回実行で行う。"""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
os.environ["REQUEST_SLEEP"] = "0"
import collect  # noqa: E402

DATA = os.path.join(os.path.dirname(__file__), "..", "data")


def danbooru_row(pid, chartags, source="", rating="g", file_url="https://cdn.donmai.us/original/a/b/x.jpg"):
    return {"id": pid, "rating": rating, "is_deleted": False, "is_banned": False, "file_url": file_url,
            "large_file_url": "https://cdn.donmai.us/sample/a/b/s.jpg", "preview_file_url": "https://cdn.donmai.us/180x180/a/b/p.jpg",
            "tag_string": "stella_sora official_art", "tag_string_character": chartags,
            "tag_string_artist": "some_artist", "created_at": "2026-12-01T10:00:00.000+09:00",
            "source": source, "score": 12}


def bsky_post(rkey, text, handle="alice.bsky.social"):
    return {"uri": f"at://did:plc:x/app.bsky.feed.post/{rkey}", "author": {"handle": handle, "displayName": "Alice"},
            "record": {"text": text, "createdAt": "2026-12-02T00:00:00Z"}, "likeCount": 5,
            "embed": {"images": [{"thumb": f"https://cdn.bsky.app/img/feed_thumbnail/{rkey}",
                                  "fullsize": f"https://cdn.bsky.app/img/feed_fullsize/{rkey}", "alt": ""}]}}


class CharTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.c = collect.Characters(os.path.join(DATA, "characters.json"), os.path.join(self.tmp, "d.json"))

    def test_roster_all_have_ja(self):
        for c in self.c.items.values():
            self.assertTrue(c["ja"].strip(), c["id"])
        self.assertGreaterEqual(len(self.c.items), 35)
        self.assertEqual(len({c["ja"] for c in self.c.items.values()}), len(self.c.items), "日本語名の重複")

    def test_tag_resolves_to_known(self):
        self.assertEqual(self.c.resolve_tag("kohaku"), "kohaku")
        self.assertEqual(self.c.resolve_tag("willow_(swimsuit)"), "willow")
        self.assertEqual(self.c.resolve_tag("amber"), "kohaku")

    def test_unknown_tag_becomes_pending_without_japanese(self):
        pid = self.c.resolve_tag("new_girl")
        self.assertTrue(pid.startswith("tag:"))
        self.assertIsNone(self.c.ja_name(pid))

    def test_text_japanese_and_boundaries(self):
        self.assertIn("kohaku", self.c.classify([], "ステラソラのコハクちゃん描きました"))
        self.assertNotIn("shia", self.c.classify([], "ロシアの風景"))        # 直前がカタカナ
        self.assertIn("freesia", self.c.classify([], "フリージア"))
        self.assertEqual(self.c.classify([], "華服クルニス").get("coronis"), 0.8)

    def test_ambiguous_english_not_matched_in_text(self):
        self.assertNotIn("hotaru", self.c.classify([], "Firefly is great #StellaSora"))
        self.assertIn("chaton", self.c.classify([], "Chaton fanart #StellaSora"))
        self.assertEqual(self.c.classify([], "ホタル").get("hotaru"), 0.6)

    def test_japanese_wiki_alias_merges_into_existing(self):
        self.c.attach_japanese("some_romaji", "チトセ", "test")
        self.assertEqual(self.c.resolve_tag("some_romaji"), "chitose")
        self.c.attach_japanese("brand_new", "ブランニュー", "test")
        self.assertEqual(self.c.ja_name("tag:brand_new"), "ブランニュー")


class CollectTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.environ["DATA_DIR"] = self.tmp
        collect.DATA_DIR = self.tmp
        for name in ("characters.json",):
            with open(os.path.join(DATA, name), encoding="utf-8") as s, open(os.path.join(self.tmp, name), "w", encoding="utf-8") as d:
                d.write(s.read())
        os.environ["CHECK_IMAGES"] = "0"

    def fake(self, url, headers=None, data=None, retries=3):
        if "danbooru" in url and "posts.json" in url:
            return [danbooru_row(1, "kohaku_(stella_sora) mystery_(stella_sora)",
                                 source="https://bsky.app/profile/alice.bsky.social/post/AAA"),
                    danbooru_row(2, "chaton_(stella_sora)", rating="q"),
                    dict(danbooru_row(3, ""), file_url=None, large_file_url=None, preview_file_url=None)]
        if "danbooru" in url and "tags.json" in url:
            return [{"name": "latecomer_(stella_sora)", "post_count": 3}]
        if "danbooru" in url and "wiki_pages" in url:
            return [{"title": "mystery_(stella_sora)", "other_names": ["ミステリ"]}]
        if "searchPosts" in url:
            return {"posts": [bsky_post("AAA", "ステラソラ コハク描きました"), bsky_post("BBB", "ステラソラ ミスティ")], "cursor": None}
        if "getPosts" in url:
            return {"posts": []}
        raise AssertionError(url)

    def run_main(self):
        with mock.patch.object(collect, "http_json", side_effect=self.fake):
            rc = collect.main()
        with open(os.path.join(self.tmp, "posts.json"), encoding="utf-8") as f:
            return rc, json.load(f)

    def test_end_to_end(self):
        rc, out = self.run_main()
        self.assertEqual(rc, 0)
        by_id = {p["id"]: p for p in out["posts"]}
        # 重複統合: Danbooru d1 と Bluesky AAA は同一(sourceがBluesky投稿URL)
        self.assertIn("d1", by_id)
        self.assertNotIn("at://did:plc:x/app.bsky.feed.post/AAA", by_id)
        merged = by_id["d1"]
        self.assertEqual({s["src"] for s in merged["srcs"]}, {"Danbooru", "Bluesky"})
        self.assertTrue(any("cdn.bsky.app" in u for u in merged["th"]), "Bluesky画像が予備候補に入る")
        self.assertIn("kohaku", merged["chars"])
        # 非g・画像なしは保存されない
        self.assertNotIn("d2", by_id)
        self.assertNotIn("d3", by_id)
        # Bluesky本文から日本語名で分類
        bb = by_id["at://did:plc:x/app.bsky.feed.post/BBB"]
        self.assertEqual(bb["chars"], ["mistique"])
        # 新キャラ: 日本語名はWikiで補完、未補完は null
        chars = {c["id"]: c for c in out["characters"]}
        self.assertEqual(chars["tag:mystery"]["ja"], "ミステリ")
        self.assertEqual(chars["kohaku"]["count"], 1)
        self.assertEqual(out["sources"]["Gelbooru"]["ok"], None)  # キー未設定→スキップ
        self.assertEqual(out["sources"]["Danbooru"]["saved"], 1)

    def test_second_run_does_not_duplicate(self):
        self.run_main()
        _, out = self.run_main()
        ids = [p["id"] for p in out["posts"]]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(ids), 2)

    def test_source_failure_isolated(self):
        def broken(url, headers=None, data=None, retries=3):
            if "danbooru" in url and "posts.json" in url:
                raise RuntimeError("HTTP 403 boom")
            return self.fake(url)
        with mock.patch.object(collect, "http_json", side_effect=broken):
            rc = collect.main()
        self.assertEqual(rc, 0)  # Blueskyは成功しているので全失敗扱いにならない
        with open(os.path.join(self.tmp, "posts.json"), encoding="utf-8") as f:
            out = json.load(f)
        self.assertFalse(out["sources"]["Danbooru"]["ok"])
        self.assertEqual(len(out["posts"]), 2)

    def test_v1_rows_migrate(self):
        db = sqlite3.connect(os.path.join(self.tmp, "posts.db"))
        db.execute("CREATE TABLE posts (id TEXT PRIMARY KEY, data TEXT NOT NULL, fetched TEXT NOT NULL)")
        old = {"url": "https://danbooru.donmai.us/posts/99", "img": "https://cdn.donmai.us/sample/o.jpg",
               "imgs": ["https://cdn.donmai.us/sample/o.jpg", "https://cdn.donmai.us/p.jpg"], "author": "x",
               "date": "2025-01-01T00:00:00", "text": "", "chars": ["Firefly"], "conf": 1.0, "src": "Danbooru",
               "orig": "", "score": 1, "official": False}
        db.execute("INSERT INTO posts VALUES('d99',?,?)", (json.dumps(old), "2025"))
        db.commit()
        db.close()
        rc, out = self.run_main()
        old_post = next(p for p in out["posts"] if p["id"] == "d99")
        self.assertEqual(old_post["chars"], ["hotaru"])

    def test_check_image_reorders(self):
        chk = {"https://cdn.donmai.us/sample/a/b/s.jpg": 403, "https://cdn.bsky.app/img/feed_thumbnail/AAA": 200}
        c = collect.Characters(os.path.join(DATA, "characters.json"), os.path.join(self.tmp, "d.json"))
        d = collect.migrate({"v": 2, "id": "d1", "src": "Danbooru", "url": "https://danbooru.donmai.us/posts/1",
                             "th": ["https://cdn.donmai.us/sample/a/b/s.jpg", "https://cdn.bsky.app/img/feed_thumbnail/AAA"],
                             "fu": ["https://x/f.jpg"], "ctags": [], "text": "", "date": "", "orig": "", "score": 0})
        rows = [("d1", "t", json.dumps(d))]
        out = collect.build_posts(rows, c, chk)
        self.assertEqual(out[0]["th"][0], "https://cdn.bsky.app/img/feed_thumbnail/AAA")


class DataFileTests(unittest.TestCase):
    def test_characters_json_has_no_english_ja(self):
        import re
        with open(os.path.join(DATA, "characters.json"), encoding="utf-8") as f:
            for c in json.load(f)["characters"]:
                self.assertFalse(re.search(r"[A-Za-z]", c["ja"]), c)


if __name__ == "__main__":
    unittest.main()
