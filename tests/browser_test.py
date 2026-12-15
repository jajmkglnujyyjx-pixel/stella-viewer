"""index.html の実ブラウザ(Chrome)テスト。
重要: 使うのは「テスト用に自分で生成した合成データと合成画像」で、実際の投稿ではない。
本番データ(data/posts.json)や本番の外部画像配信元での表示確認ではない点に注意。
合成サーバーには『Refererが付いていると403を返す』画像を用意し、ホットリンク制限を模擬する。"""
import http.server
import json
import os
import shutil
import socketserver
import sys
import tempfile
import threading
import io
import random
from playwright.sync_api import sync_playwright
from PIL import Image, ImageDraw

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
SHOTS = os.environ.get("SHOTS", "/tmp/shots")
os.makedirs(SHOTS, exist_ok=True)
site = tempfile.mkdtemp()
os.makedirs(os.path.join(site, "data"))
shutil.copy(os.path.join(ROOT, "index.html"), site)

chars = json.load(open(os.path.join(ROOT, "data", "characters.json"), encoding="utf-8"))["characters"]
random.seed(1)
state = {"referer_seen": 0, "hot_ok": 0}


def png(n):
    w, h = 800, random.Random(n).choice([1000, 1000, 1100, 800])
    im = Image.new("RGB", (w, h))
    d = ImageDraw.Draw(im)
    r = random.Random(n)
    c1 = (r.randint(40, 200), r.randint(40, 200), r.randint(120, 255))
    c2 = (r.randint(120, 255), r.randint(40, 200), r.randint(40, 200))
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(a * (1 - t) + b * t) for a, b in zip(c1, c2)))
    d.ellipse([w // 2 - 160, h // 2 - 160, w // 2 + 160, h // 2 + 160], outline="white", width=10)
    d.text((w // 2 - 20, h // 2 - 6), f"#{n}", fill="white")
    buf = io.BytesIO(); im.save(buf, "PNG")
    return buf.getvalue()


class H(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *a, **k):
        super().__init__(*a, directory=site, **k)

    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p.startswith("/img/") or p.startswith("/hot/"):
            if p.startswith("/hot/") and self.headers.get("Referer"):
                state["referer_seen"] += 1
                self.send_error(403, "hotlink")
                return
            if p.startswith("/hot/"):
                state["hot_ok"] += 1
            n = int(p.rsplit("/", 1)[1].split(".")[0])
            body = png(n)
            self.send_response(200); self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            return
        if p.startswith("/missing/"):
            self.send_error(404); return
        super().do_GET()


socketserver.TCPServer.allow_reuse_address = True
srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
B = f"http://127.0.0.1:{port}"

# --- 合成投稿 ---
posts = []
for i in range(60):
    cid = chars[i % len(chars)]["id"]
    ids = [cid] if i % 9 else [cid, chars[(i + 5) % len(chars)]["id"]]
    if i == 11:
        ids = ["tag:unknown_one"]
    if i == 12:
        ids = []
    th, fu = [f"{B}/img/{i}.png"], [f"{B}/img/{i}.png"]
    if i % 10 == 0 and i != 0:
        th = [f"{B}/missing/{i}.png", f"{B}/img/{i}.png"]          # 1番目404 → 2番目で成功
    if i % 10 == 3:
        th = [f"{B}/hot/{i}.png"]                                   # Referer付きは403
    if i == 7:
        th = fu = [f"{B}/missing/7.png"]                             # 全滅
    posts.append({"id": f"t{i}", "url": f"https://example.test/post/{i}", "src": "テスト", "srcs": [{"src": "テスト", "url": f"https://example.test/post/{i}"}],
                  "th": th, "fu": fu, "img": fu[0], "author": f"author{i}", "date": f"2026-12-{(i % 28) + 1:02d}T00:00:00Z",
                  "text": "", "chars": ids, "conf": {}, "score": i, "official": i % 7 == 0, "img_status": 404 if i == 7 else None})
counts = {}
for p in posts:
    for c in p["chars"]:
        counts[c] = counts.get(c, 0) + 1
charlist = [{"id": c["id"], "ja": c["ja"], "count": counts.get(c["id"], 0)} for c in chars]
charlist.append({"id": "tag:unknown_one", "ja": None, "count": 1})
json.dump({"updated": "2026-12-15T00:00:00+00:00", "errors": [], "sources": {}, "characters": charlist, "posts": posts},
          open(os.path.join(site, "data", "posts.json"), "w", encoding="utf-8"), ensure_ascii=False)

results = []


def check(name, cond, detail=""):
    results.append((name, bool(cond)))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


with sync_playwright() as pw:
    br = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    ctx = br.new_context(viewport={"width": 1280, "height": 900}, color_scheme="light", locale="ja-JP")
    page = ctx.new_page()
    proxy_hits = []
    page.route("**/wsrv.nl/**", lambda r: (proxy_hits.append(r.request.url), r.abort()))
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(B + "/index.html")
    page.wait_for_selector(".card")

    check("件数表示が60件", "60 件" in page.inner_text("#count"), page.inner_text("#count"))
    # 画像は画面に近づいてから読む設計。ユーザーと同じく実際にスクロールして全カードを通過させる。
    h = page.evaluate("document.body.scrollHeight")
    for y in range(0, h + 800, 500):
        page.evaluate(f"window.scrollTo(0,{y})"); page.wait_for_timeout(120)
    page.wait_for_timeout(1500)
    n_cards = page.eval_on_selector_all(".card", "e=>e.length")
    ok = page.eval_on_selector_all(".media img.ok", "els=>els.filter(e=>e.naturalWidth>0).length")
    check("表示した全カードのうち実際に描画された枚数(失敗想定1枚を除く)", n_cards == 48 and ok == n_cards - 1, f"cards={n_cards} ok={ok}")
    check("Referer付き403の画像(hot)がno-referrerで表示された", state["hot_ok"] > 0 and state["referer_seen"] == 0,
          f"ok={state['hot_ok']} referer_seen={state['referer_seen']}")
    page.evaluate("window.scrollTo(0,0)")
    c10 = page.query_selector('.card[data-id="t10"] img')
    check("404の次候補へフォールバックして表示(t10)", c10 and c10.evaluate("e=>e.naturalWidth>0"))
    # 全滅カード
    f7 = page.query_selector('.card[data-id="t7"] .fail')
    page.wait_for_timeout(500)
    f7 = page.query_selector('.card[data-id="t7"] .fail')
    check("全候補失敗の投稿に原因付きの失敗表示が出る", f7 and "通り試行" in f7.inner_text() and "HTTP 404" in f7.inner_text(), f7.inner_text() if f7 else "none")
    check("失敗時に中継(wsrv.nl)も試行された", len(proxy_hits) >= 1, str(len(proxy_hits)))
    check("画像統計がフッターに出る", "失敗" in page.inner_text("#imgstat"), page.inner_text("#imgstat"))

    # 検索と選択は別
    before = page.eval_on_selector("#ch", "e=>e.value")
    page.fill("#q", "こは")
    opts = page.eval_on_selector_all("#ch option", "os=>os.map(o=>o.textContent)")
    check("ひらがな検索でコハクが候補に出る", any(o.startswith("コハク") for o in opts), str(opts))
    check("検索入力だけでは選択が変わらない", page.eval_on_selector("#ch", "e=>e.value") == before == "")
    check("検索入力だけでは一覧が変わらない", "60 件" in page.inner_text("#count"))
    page.fill("#q", "zzzz")
    opts = page.eval_on_selector_all("#ch option", "os=>os.map(o=>o.textContent)")
    check("一致なし表示", any("一致するキャラクターがありません" in o for o in opts))
    page.fill("#q", "")
    # 選択
    page.select_option("#ch", "kohaku")
    exp = counts["kohaku"]
    check("コハク選択で該当イラストのみ", f"{exp} 件" in page.inner_text("#count"), page.inner_text("#count"))
    page.fill("#q", "ミスティ")
    check("選択後に別の語を検索しても選択は維持", page.eval_on_selector("#ch", "e=>e.value") == "kohaku")
    page.fill("#q", "")
    page.select_option("#ch", "")
    check("「すべて」で全件に戻る", "60 件" in page.inner_text("#count"))
    page.select_option("#ch", "?")
    check("キャラクター未判定の絞り込み", "1 件" in page.inner_text("#count"), page.inner_text("#count"))
    page.select_option("#ch", "")

    # 日本語のみ
    texts = page.eval_on_selector_all("#ch option, .names", "els=>els.map(e=>e.textContent)")
    bad = [t for t in texts if __import__("re").search(r"[A-Za-z]", t)]
    check("選択欄・カードのキャラクター名に英字が出ない", not bad, str(bad[:5]))
    check("日本語名未確認は「名称未確認」表示", any("名称未確認" in t for t in texts))

    # 種類・並べ替え
    page.select_option("#kind", "official")
    n_off = sum(1 for p in posts if p["official"])
    check("公式のみ", f"{n_off} 件" in page.inner_text("#count"))
    page.select_option("#kind", "")
    page.select_option("#sort", "old")
    first_old = page.eval_on_selector(".card", "e=>e.dataset.id")
    page.select_option("#sort", "new")
    first_new = page.eval_on_selector(".card", "e=>e.dataset.id")
    check("新しい順/古い順で先頭が変わる", first_old != first_new)

    # ライトボックス
    page.click('.card[data-id="%s"] .media' % first_new)
    page.wait_for_selector("#lb.open")
    page.wait_for_timeout(600)
    lbok = page.eval_on_selector("#lb-stage img", "e=>e.naturalWidth>0 && e.style.opacity=='1'")
    check("拡大表示で画像が表示される", lbok)
    check("元投稿リンクが設定される", page.get_attribute("#lb-src", "href").startswith("https://example.test/post/"))
    page.keyboard.press("ArrowRight"); page.wait_for_timeout(300)
    check("→キーで次のイラスト", page.eval_on_selector("#lb-names", "e=>e.textContent") != "")
    page.screenshot(path=f"{SHOTS}/lightbox.png")
    page.keyboard.press("Escape")
    check("Escで閉じる", not page.eval_on_selector("#lb", "e=>e.classList.contains('open')"))

    # お気に入り
    page.click('.card[data-id="%s"] .heart' % first_new)
    page.reload(); page.wait_for_selector(".card")
    check("リロード後もお気に入りが維持", page.eval_on_selector('.card[data-id="%s"] .heart' % first_new, "e=>e.classList.contains('on')"))
    page.click("#fav")
    check("お気に入りのみ表示(1件)", "1 件" in page.inner_text("#count"), page.inner_text("#count"))
    page.click('.card .heart')
    check("お気に入り解除で空表示", page.query_selector(".empty") is not None)
    page.click("#fav")

    # テーマ
    page.wait_for_timeout(1200)
    page.screenshot(path=f"{SHOTS}/light.png")
    page.click("#theme"); page.wait_for_timeout(300)
    check("ダークモードに切替", page.eval_on_selector("html", "e=>e.classList.contains('dark')"))
    check("星の装飾がダークで表示", page.eval_on_selector("#stars", "e=>getComputedStyle(e).display")=="block")
    page.screenshot(path=f"{SHOTS}/dark.png")
    page.reload(); page.wait_for_selector(".card")
    check("テーマが保存される", page.eval_on_selector("html", "e=>e.classList.contains('dark')"))
    check("ページエラーなし", not errors, str(errors))

    # 端末設定(初回)
    ctx2 = br.new_context(viewport={"width": 390, "height": 800}, color_scheme="dark", is_mobile=True, has_touch=True, locale="ja-JP")
    m = ctx2.new_page(); m.route("**/wsrv.nl/**", lambda r: r.abort())
    m.goto(B + "/index.html"); m.wait_for_selector(".card"); m.wait_for_timeout(1200)
    check("初回は端末のダーク設定に従う", m.eval_on_selector("html", "e=>e.classList.contains('dark')"))
    sw = m.evaluate("document.documentElement.scrollWidth"); cw = m.evaluate("document.documentElement.clientWidth")
    check("スマホ幅で横スクロールなし", sw <= cw, f"{sw}>{cw}")
    cols = m.evaluate("getComputedStyle(document.getElementById('gallery')).gridTemplateColumns.split(' ').length")
    check("スマホは2列", cols == 2, str(cols))
    m.screenshot(path=f"{SHOTS}/mobile_dark.png")
    br.close()

fails = [n for n, ok in results if not ok]
print(f"\n{len(results) - len(fails)}/{len(results)} passed")
sys.exit(1 if fails else 0)
