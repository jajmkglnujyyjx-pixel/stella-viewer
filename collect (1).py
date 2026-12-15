import json,os,re,sqlite3,time,datetime as dt,urllib.request as U,urllib.parse as P
# 名前:日本語名（出典: stellasora.miraheze.org / game8.jp。公式一覧との照合は未完了）
SEED="Allie Amber:コハク Ann Canace Caramel Chaton:シャトン Chitose:チトセ Chixia:チーシア Coronis:クルニス Cosette Donna:トーナ Eleanor Firefly:ホタル Firenze:フィレン Flora Freesia:フリージア Fuyuka:フユカ Gerie Iris Jinglin:ジンリン Kaede:カエデ Karin:カリン Kasimira Laru:ラール Leafia Minova:ミネルバ Mistique:ミスティ Nanoha:ナノハ Nazuka:ナツカ Nazuna:ナズナ Noya Otoha:オトハ Ridge Shia:シア Shimiao Sparkla:スパクル Teresa:テレサ Tilia:ティリア Willow:ウィロー Wraith:レイス ユンショ ニュクス ダリシア マイナ オーロラ イオリ エリー セイナ ヴェルジュ ヴェルナー ベアトリス ポーシア カナタ ブロッチ グレイ"
chars={n:j for n,_,j in (x.partition(':') for x in SEED.split())}
UA={'User-Agent':'StellaSoraViewer/1.0 (fan gallery)'}
def get(url,head={},body=None):
    r=U.Request(url,data=body and json.dumps(body).encode(),headers={**UA,**head,'Content-Type':'application/json'})
    time.sleep(1); return json.load(U.urlopen(r,timeout=30))
def match(text):
    out=[]
    for n,j in chars.items():
        a=n.isascii() and re.search(rf'(?<![a-z]){n}(?![a-z])',text,re.I)
        k=j or (not n.isascii() and n)
        if a or (k and re.search(rf'(?<![ァ-ヶー]){k}(?![ァ-ヶー])',text)): out.append(n)
    return out
def danbooru():
    for page in range(1,6):
        rows=get(f'https://danbooru.donmai.us/posts.json?tags=stella_sora&limit=200&page={page}')
        for p in rows:
            key=f"d{p.get('id')}"
            if p.get('rating')!='g' or p.get('is_deleted') or p.get('is_banned') or not p.get('preview_file_url'):
                yield key,None; continue
            cs=[]
            for t in p['tag_string_character'].split():
                if not t.endswith('_(stella_sora)'): continue
                base=t[:-14]
                hit=match(base.replace('_',' ')) or [base.split('_(')[0].replace('_',' ').title()]
                for c in hit: chars.setdefault(c,''); cs.append(c)
            yield key,dict(url=f"https://danbooru.donmai.us/posts/{p['id']}",img=p.get('large_file_url') or p['preview_file_url'],
              author=p['tag_string_artist'] or '不明',date=p['created_at'],text='',chars=sorted(set(cs)),conf=1.0,
              src='Danbooru',orig=p.get('source',''),score=p.get('score',0),official='official_art' in p['tag_string'].split())
        if len(rows)<200: break
def bsky(db):
    h,pw=os.getenv('BSKY_HANDLE'),os.getenv('BSKY_APP_PASSWORD')
    if not(h and pw): return
    api='https://bsky.social/xrpc/'
    a={'Authorization':'Bearer '+get(api+'com.atproto.server.createSession',body={'identifier':h,'password':pw})['accessJwt']}
    def conv(p):
        imgs=(p.get('embed') or {}).get('images')
        labels=p.get('labels',[])+p['author'].get('labels',[])
        if not imgs or any(l['val'] in('porn','sexual','nudity','graphic-media') for l in labels): return None
        t=p['record'].get('text','')
        return dict(url=f"https://bsky.app/profile/{p['author']['handle']}/post/{p['uri'].split('/')[-1]}",img=imgs[0]['thumb'],
          author=p['author'].get('displayName') or p['author']['handle'],date=p['record']['createdAt'],text=t,chars=match(t),conf=0.8,
          src='Bluesky',orig='',score=p.get('likeCount',0),official=False)
    for q in ('ステラソラ','"Stella Sora"','#StellaSora','#ステラソラ'):
        for p in get(api+'app.bsky.feed.searchPosts?limit=100&sort=latest&q='+P.quote(q),a)['posts']:
            yield p['uri'],conv(p)
    old=[r[0] for r in db.execute("select id from posts where id like 'at:%'")]
    for i in range(0,len(old),25):   # 削除確認と人気数の更新
        part=old[i:i+25]
        found={p['uri']:p for p in get(api+'app.bsky.feed.getPosts?'+P.urlencode({'uris':part},doseq=True),a)['posts']}
        for u in part: yield u,conv(found[u]) if u in found else None
JA_FIX={'Tyrant':'魔王','Female Tyrant':'魔王（女性）'}
def ja_names():   # Danbooruのタグ解説ページ(wiki)にある日本語名を自動で取り込む
    for r in get('https://danbooru.donmai.us/wiki_pages.json?search[title]=*_(stella_sora)&only=title,other_names&limit=200'):
        t=r['title']
        ja=next((n for n in r.get('other_names') or [] if re.search(r'[\u3040-\u30ff\u4e00-\u9fff]',n)),None)
        if not t.endswith('_(stella_sora)') or not ja: continue
        base=t[:-14]
        for k in match(base.replace('_',' ')) or [base.split('_(')[0].replace('_',' ').title()]:
            if k in chars and not chars[k]: chars[k]=ja
def main():
    os.makedirs('data',exist_ok=True)
    db=sqlite3.connect('data/posts.db')
    db.execute('create table if not exists posts(id text primary key,data text,fetched text)')
    now=dt.datetime.now(dt.timezone.utc).isoformat(); errors=[]
    for name,source in (('Danbooru',danbooru()),('Bluesky',bsky(db))):
        try:
            for k,v in source:
                if v: db.execute('replace into posts values(?,?,?)',(k,json.dumps(v,ensure_ascii=False),now))
                else: db.execute('delete from posts where id=?',(k,))
            db.commit()
        except Exception as e: errors.append(f'{name}: {e}'); print(errors[-1])
    try: ja_names()
    except Exception as e: errors.append(f'名前: {e}'); print(errors[-1])
    for k,v in JA_FIX.items():
        if k in chars and not chars[k]: chars[k]=v
    posts=[{**json.loads(d),'fetched':f} for d,f in db.execute('select data,fetched from posts')]
    for p in posts:
        for c in p['chars']: chars.setdefault(c,'')
    dup={m[1] for p in posts if (m:=re.search(r'bsky\.app/profile/[^/]+/post/(\w+)',p['orig']))}
    posts=[p for p in posts if not(p['src']=='Bluesky' and p['url'].split('/')[-1] in dup)]
    json.dump(dict(updated=now,errors=errors,chars=chars,posts=posts),open('data/posts.json','w'),ensure_ascii=False)
    print(len(posts),'件')
if __name__=='__main__': main()
