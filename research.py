"""
毎日のリサーチ：どんな投稿が伸びているかを集める

1. 自分の投稿（直近7日）の表示回数・いいね等を取得する（Owned Reads: 1件 $0.001）
2. 似たジャンル（副業・会社員・仕事の疲れ）で反応の多い投稿を検索する（1件 $0.005）

結果は research/YYYY-MM-DD.json と research/latest.md に保存する。
公開リポジトリなので、他の人の投稿は本文を保存せず、
「書き出しの型・長さ・テーマ」などの特徴と数字だけを残す。
"""
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
OUT = Path("research")
OWN_DAYS = 7
GENRE_PER_QUERY = 25  # 2クエリ × 25件 = 1日50件（約 $0.25）
GENRE_QUERIES = [
    "副業 (会社員 OR 本業 OR 仕事終わり OR 帰宅後) lang:ja -is:retweet -is:reply -has:links",
    "(仕事 OR 会社 OR 職場) (疲れ OR しんどい OR 余白 OR 帰り道) lang:ja -is:retweet -is:reply -has:links",
]
# テーマの出現を数える語（他人の本文は保存しないため、語の有無だけ記録する）
THEMES = {
    "副業": ["副業"], "お金・給料": ["給料", "お金", "貯金", "円", "手取り"],
    "疲れ": ["疲れ", "しんどい", "眠", "だる"], "通勤": ["通勤", "電車", "満員"],
    "朝": ["朝", "起き"], "夜・帰宅後": ["夜", "帰宅", "帰り"], "休日": ["休日", "土日", "週末"],
    "上司・職場": ["上司", "職場", "同僚", "会社"], "転職": ["転職"],
    "ライター・ブログ": ["ライター", "ブログ", "記事"], "物販": ["物販", "メルカリ", "せどり"],
    "家族": ["家族", "弟", "妹", "母", "父"], "習慣・時間": ["習慣", "時間", "分だけ", "毎日"],
    "気持ち": ["不安", "焦", "嬉し", "悔し", "自分を"],
}
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿]")


def first_line(text: str) -> str:
    return next((l.strip() for l in text.splitlines() if l.strip()), "")


def width(text: str) -> int:
    """全角換算の字数（Xの数え方 ÷ 2）"""
    w = sum(2 if unicodedata.east_asian_width(c) in ("W", "F", "A") else 1 for c in text)
    return (w + 1) // 2


def hook_type(text: str) -> str:
    """一言目の型（2026/12/22からの「話しかける形」の4つの型を先に判定）"""
    h = first_line(text)
    if re.search(r"[①②③].*[①②③]", h):
        return "選択式"
    if re.search(r"(人へ|方へ|あなたへ)[。！!]?$", h):
        return "呼びかけ"
    if h.endswith(("？", "?")) or re.search(r"(ですか|ますか|ません\?|ない？|しない？)", h):
        return "問いかけ"
    if re.search(r"(よね|だよね|でしょ|じゃない)[。！!]?$", h):
        return "代弁"
    if re.match(r"^[0-9０-９]", h) or re.search(r"[0-9０-９]+(円|分|時間|日|件|万|年|歳|割|%)", h):
        return "数字"
    if h.startswith(("「", "『")):
        return "セリフ"
    if re.search(r"(つ|選|コツ|方法|理由)$", h) or re.search(r"[①②③]", text):
        return "まとめ・リスト"
    return "感情・場面"


def features(text: str) -> dict:
    lines = [l for l in text.splitlines() if l.strip()]
    return {
        "hook_type": hook_type(text),
        "hook_len": width(first_line(text)),
        "length": width(text),
        "lines": len(lines),
        "emoji": len(EMOJI_RE.findall(text)),
        "has_number": bool(re.search(r"[0-9０-９]", text)),
        "themes": [k for k, words in THEMES.items() if any(w in text for w in words)],
    }


def score(m: dict) -> int:
    return (m.get("like_count", 0) + 2 * m.get("retweet_count", 0)
            + 2 * m.get("reply_count", 0) + 2 * m.get("quote_count", 0)
            + m.get("bookmark_count", 0))


def client():
    import tweepy
    return tweepy.Client(
        consumer_key=os.environ["X_API_KEY"],
        consumer_secret=os.environ["X_API_SECRET"],
        access_token=os.environ["X_ACCESS_TOKEN"],
        access_token_secret=os.environ["X_ACCESS_TOKEN_SECRET"],
    )


def fetch_own(c) -> list[dict]:
    me = c.get_me(user_auth=True).data
    start = datetime.now(timezone.utc) - timedelta(days=OWN_DAYS)
    res = c.get_users_tweets(
        me.id, max_results=50, start_time=start, exclude=["retweets", "replies"],
        tweet_fields=["created_at", "public_metrics"], user_auth=True)
    out = []
    for t in res.data or []:
        m = dict(t.public_metrics or {})
        at = t.created_at.astimezone(JST)
        out.append({"id": str(t.id), "posted_at": at.isoformat(), "hour": at.hour,
                    "text": t.text, "metrics": m, "score": score(m), **features(t.text)})
    return sorted(out, key=lambda x: x["posted_at"])


def fetch_genre(c) -> list[dict]:
    seen, out = set(), []
    for q in GENRE_QUERIES:
        res = c.search_recent_tweets(
            q, max_results=GENRE_PER_QUERY, sort_order="relevancy",
            tweet_fields=["created_at", "public_metrics", "lang"], user_auth=True)
        for t in res.data or []:
            if t.id in seen or "PR" in t.text or "#" in t.text:
                continue
            seen.add(t.id)
            m = dict(t.public_metrics or {})
            at = t.created_at.astimezone(JST)
            out.append({"url": f"https://x.com/i/web/status/{t.id}", "hour": at.hour,
                        "metrics": m, "score": score(m), **features(t.text)})
    return sorted(out, key=lambda x: -x["score"])


def summarize(own: list[dict], genre: list[dict], today: str) -> str:
    L = [f"# リサーチ {today}（自動作成）", "",
         "数字は取得時点のもの。score = いいね + 2×(リポスト・返信・引用) + ブックマーク。", ""]
    L += [f"## 自分の投稿（直近{OWN_DAYS}日・{len(own)}件）", "",
          "| 投稿日時 | 表示 | いいね | 返信 | score | 書き出し | 書き出しの一文 |",
          "|---|---|---|---|---|---|---|"]
    for p in sorted(own, key=lambda x: -x["metrics"].get("impression_count", 0)):
        m = p["metrics"]
        L.append(f"| {p['posted_at'][5:16].replace('T', ' ')} | {m.get('impression_count', 0)} "
                 f"| {m.get('like_count', 0)} | {m.get('reply_count', 0)} | {p['score']} "
                 f"| {p['hook_type']} | {first_line(p['text'])[:40]} |")
    if own:
        L += ["", "### 書き出しの型・時間帯ごとの平均（表示回数／返信数）", ""]
        for key, label in (("hook_type", "書き出し"), ("hour", "時間帯")):
            groups: dict = {}
            for p in own:
                m = p["metrics"]
                groups.setdefault(p[key], []).append((m.get("impression_count", 0), m.get("reply_count", 0)))
            L.append(f"- {label}: " + "、".join(
                f"{k}{'時' if key == 'hour' else ''} 表示{sum(a for a, _ in v) // len(v)}・"
                f"返信{sum(b for _, b in v) / len(v):.2f}（{len(v)}件）"
                for k, v in sorted(groups.items(), key=lambda kv: -sum(a for a, _ in kv[1]) / len(kv[1]))))
    L += ["", f"## 似たジャンルの伸びている投稿（{len(genre)}件・本文は保存しない）", ""]
    top = genre[:15]
    if genre:
        rest = genre[15:] or genre
        def share(items, f):
            return round(100 * sum(1 for g in items if f(g)) / max(len(items), 1))
        L += ["上位15件とそれ以外の比較：", ""]
        for t in sorted({g["hook_type"] for g in genre}):
            L.append(f"- 書き出し「{t}」: 上位 {share(top, lambda g: g['hook_type'] == t)}% / "
                     f"その他 {share(rest, lambda g: g['hook_type'] == t)}%")
        for k in THEMES:
            a, b = share(top, lambda g: k in g["themes"]), share(rest, lambda g: k in g["themes"])
            if a or b:
                L.append(f"- テーマ「{k}」: 上位 {a}% / その他 {b}%")
        avg = lambda items, f: round(sum(f(g) for g in items) / max(len(items), 1), 1)
        L.append(f"- 平均の長さ（全角）: 上位 {avg(top, lambda g: g['length'])} / その他 {avg(rest, lambda g: g['length'])}")
        L.append(f"- 平均の行数: 上位 {avg(top, lambda g: g['lines'])} / その他 {avg(rest, lambda g: g['lines'])}")
        L.append(f"- 数字を含む割合: 上位 {share(top, lambda g: g['has_number'])}% / その他 {share(rest, lambda g: g['has_number'])}%")
        L += ["", "| score | いいね | 時間帯 | 書き出し | 長さ | 行数 | テーマ | URL |", "|---|---|---|---|---|---|---|---|"]
        for g in top:
            L.append(f"| {g['score']} | {g['metrics'].get('like_count', 0)} | {g['hour']}時 | {g['hook_type']} "
                     f"| {g['length']} | {g['lines']} | {'・'.join(g['themes'])} | {g['url']} |")
    return "\n".join(L) + "\n"


def main() -> int:
    today = f"{datetime.now(JST):%Y-%m-%d}"
    path = OUT / f"{today}.json"
    if path.exists() and os.environ.get("FORCE", "").lower() not in ("1", "true"):
        print(f"{path} はすでにあります（今日のリサーチは済み）")
        return 0
    c = client()
    own, genre = [], []
    try:
        own = fetch_own(c)
    except Exception as e:
        print(f"自分の投稿の取得に失敗: {e}")
    try:
        genre = fetch_genre(c)
    except Exception as e:
        print(f"ジャンル検索に失敗: {e}")
    if not own and not genre:
        print("データが取れなかったため保存しません")
        return 1
    OUT.mkdir(exist_ok=True)
    path.write_text(json.dumps({"date": today, "own": own, "genre": genre},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    (OUT / "latest.md").write_text(summarize(own, genre, today), encoding="utf-8")
    print(f"保存しました: 自分 {len(own)}件 / ジャンル {len(genre)}件")
    return 0


if __name__ == "__main__":
    sys.exit(main())
