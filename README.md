# 公開手順
1. GitHubで公開リポジトリを作り、中身をすべてアップロード（.githubフォルダも）
2. Settings → Pages → Source を「GitHub Actions」に
3. （Blueskyを使う場合）Settings → Secrets → Actions に BSKY_HANDLE と BSKY_APP_PASSWORD（アプリパスワード）を登録
4. Actions → update → Run workflow。以後3時間ごとに自動更新

手元で試す: `python collect.py && python -m http.server` → http://localhost:8000
