"""
「X投稿キュー」ドキュメント（リンク共有・閲覧のみ）から翌日分の投稿文を取り込む

毎日17:44の自動作成が、キューのドキュメントを次の形で書きかえる:

    DATE: 2026-12-14

    1本目の投稿
    ---
    2本目の投稿
    ...

このスクリプトはそれを読み、posts/2026-12-14.txt に保存して確認用プレビューを出す。
内容が前回と同じなら何もしない。過去の日付は無視する。
投稿リレー（post.py）が30分ごとに呼ぶほか、sync.yml から手動でも動かせる。
"""
import re
import sys
import urllib.request
from datetime import datetime

QUEUE_DOC_ID = "1hHqeQqGVVIP64nkP2XmHqsmW8JiA8SkIJY4DLu_RIUA"
EXPORT_URL = f"https://docs.google.com/document/d/{QUEUE_DOC_ID}/export?format=txt"


def fetch_queue() -> str:
    req = urllib.request.Request(EXPORT_URL, headers={"User-Agent": "x-autopost"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8-sig")


def parse_queue(raw: str):
    """(日付, 投稿ファイルの中身) を返す。形式が違えば (None, 理由)"""
    text = raw.replace("\ufeff", "").replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ")
    lines = [l.rstrip() for l in text.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        return None, "キューが空です"
    m = re.match(r"^(?:DATE|日付)\s*[:：]\s*(\d{4}-\d{2}-\d{2})$", lines[0].strip())
    if not m:
        return None, f"1行目が「DATE: YYYY-MM-DD」ではありません: {lines[0][:40]}"
    body = "\n".join(lines[1:]).strip("\n")
    body = re.sub(r"\n{3,}", "\n\n", body)                    # 空行は1行まで
    body = re.sub(r"\n*^-{3,}$\n*", "\n---\n", body, flags=re.M)  # 区切り線の前後の空行をそろえる
    return m.group(1), body.strip("\n") + "\n"


def sync(verbose: bool = True) -> bool:
    """キューを取り込む。新しい内容を保存したら True"""
    import ghapi
    import review
    from post import JST, parse_posts

    date_str, content = parse_queue(fetch_queue())
    if date_str is None:
        print(f"キューの取り込みをスキップ: {content}")
        return False
    if date_str < f"{datetime.now(JST):%Y-%m-%d}":
        if verbose:
            print(f"キューの日付 {date_str} は過去なので無視します")
        return False
    posts = parse_posts(content)
    if len(posts) != 5:
        print(f"⚠️ キュー {date_str} の投稿が {len(posts)} 本です（5本のはず）。取り込みません")
        return False
    path = f"posts/{date_str}.txt"
    if (ghapi.get_file(path) or "").strip() == content.strip():
        if verbose:
            print(f"{path} は最新です")
        return False
    ghapi.put_file(path, content, f"{date_str[5:].replace('-', '/')}の投稿文をキューから取り込み")
    h = ghapi.content_hash(content)
    issue = ghapi.find_issue(date_str) or ghapi.create_issue(date_str)
    ghapi.comment(issue["number"], review.render(date_str, posts, h))
    print(f"{path} を保存し、確認用プレビューを出しました（Issue #{issue['number']}）")
    return True


if __name__ == "__main__":
    try:
        sync()
    except Exception as e:
        print(f"キューの取り込みに失敗: {e}")
        sys.exit(1)
