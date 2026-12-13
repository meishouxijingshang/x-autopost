"""
X 自動投稿スクリプト
- posts/YYYY-MM-DD.txt から、その日の投稿を読み込む（"---" の行で区切る）
- 投稿枠: 8時, 10時, 12時, 18時, 21時（日本時間）。各枠の中の「分」はランダム
- 確認用Issueで「OK」とコメントされた内容だけを投稿する

GitHubの定期実行(cron)は数時間遅れることがあるため、時刻どおりに投稿できるよう
「次の投稿時刻まで待って投稿 → 6時間近くたったら自分自身を起動し直す」
というリレー方式で動く。cronは、リレーが途切れたときの再開用。
"""
import hashlib
import json
import os
import subprocess
import sys
import time
import unicodedata
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

JST = ZoneInfo("Asia/Tokyo")
SLOT_HOURS = [8, 10, 12, 18, 21]  # 1番目〜5番目の投稿に対応
RUN_BUDGET = timedelta(minutes=330)  # 1回の実行で待てる時間（GitHubの上限は6時間）
LATE_LIMIT = timedelta(minutes=45)   # 予定時刻からこれ以上遅れた枠は投稿しない
RESEARCH_AFTER = 10                  # この枠の投稿のあとに毎日のリサーチを起動する


def env_true(name: str) -> bool:
    return os.environ.get(name, "").lower() in ("1", "true", "yes")


def x_weight(text: str) -> int:
    """Xの文字数カウント（日本語などの全角は2、半角は1）の概算"""
    return sum(2 if unicodedata.east_asian_width(c) in ("W", "F", "A") else 1 for c in text)


def parse_posts(raw: str) -> list[str]:
    raw = raw.replace("\r\n", "\n")
    posts = [p.strip() for p in raw.split("\n---\n")]
    return [p for p in posts if p]


def planned_time(date: datetime, hour: int) -> datetime:
    """その日・その枠の投稿時刻（分・秒はランダムだが、何度計算しても同じになる）"""
    seed = int(hashlib.sha256(f"{date:%Y-%m-%d}-{hour}".encode()).hexdigest(), 16)
    return date.replace(hour=hour, minute=seed % 60, second=(seed // 60) % 60,
                        microsecond=0)


def slot_marks(date_str: str, hour: int):
    return (f"✅ {hour}時台に投稿しました", f"⏭️ {hour}時台の投稿")


def already_handled(date_str: str, hour: int) -> bool:
    import ghapi
    issue = ghapi.find_issue(date_str)
    if not issue:
        return False
    marks = slot_marks(date_str, hour)
    return any(m in c["body"] for c in ghapi.comments(issue["number"]) for m in marks)


def post_slot(date_str: str, hour: int, dry_run: bool) -> None:
    """1つの枠を投稿する（未承認・投稿文なし・投稿済みならスキップ）"""
    import ghapi
    slot = SLOT_HOURS.index(hour)
    raw = ghapi.get_file(f"posts/{date_str}.txt")
    if raw is None:
        print(f"posts/{date_str}.txt がありません")
        return
    posts = parse_posts(raw)
    if slot >= len(posts):
        print(f"{date_str} の {slot + 1} 番目の投稿がないためスキップします")
        return
    text = posts[slot]

    issue = ghapi.find_issue(date_str)
    h = ghapi.content_hash(raw)
    if not issue or not ghapi.is_approved(ghapi.comments(issue["number"]), h):
        print(f"{date_str} {hour}時台：未承認のためスキップします")
        if issue and not dry_run:
            ghapi.comment(issue["number"],
                          f"⏭️ {hour}時台の投稿は、OKがなかったためスキップしました。")
        return

    done_mark = slot_marks(date_str, hour)[0]
    if any(done_mark in c["body"] for c in ghapi.comments(issue["number"])):
        print(f"{date_str} {hour}時台：すでに投稿済みです")
        return

    if x_weight(text) > 280:
        print(f"文字数オーバーです（全角約140字まで）:\n{text}")
        if not dry_run:
            ghapi.comment(issue["number"],
                          f"⚠️ {hour}時台の投稿は文字数オーバーのため投稿できませんでした。")
        return

    if dry_run:
        print(f"[テストモード] {date_str} {hour}時台・承認済み。投稿予定の文:\n{text}")
        return

    import tweepy
    client = tweepy.Client(
        consumer_key=os.environ["X_API_KEY"],
        consumer_secret=os.environ["X_API_SECRET"],
        access_token=os.environ["X_ACCESS_TOKEN"],
        access_token_secret=os.environ["X_ACCESS_TOKEN_SECRET"],
    )
    res = client.create_tweet(text=text)
    url = f"https://x.com/i/web/status/{res.data['id']}"
    print(f"投稿しました: {url}")
    ghapi.comment(issue["number"], f"{done_mark}: {url}")
    if slot == min(len(posts), len(SLOT_HOURS)) - 1:
        ghapi.close_issue(issue["number"])


def next_slot(now: datetime, handled: set):
    """まだ処理していない、次の投稿枠（日付, 時, 予定時刻）"""
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for d in (today, today + timedelta(days=1)):
        for hour in SLOT_HOURS:
            t = planned_time(d, hour)
            key = (f"{d:%Y-%m-%d}", hour)
            if key in handled or t < now - LATE_LIMIT:
                continue
            if t <= now + timedelta(minutes=1) and already_handled(*key):
                handled.add(key)
                continue
            return key[0], hour, t
    return None


def dispatch(workflow: str) -> bool:
    r = subprocess.run(["gh", "workflow", "run", workflow, "--ref", "main"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"{workflow} の起動に失敗: {r.stderr}")
    return r.returncode == 0


def relaunch() -> None:
    """自分自身（このワークフロー）をもう一度起動する"""
    if dispatch(os.environ.get("WORKFLOW_FILE", "x-post.yml")):
        print("次のリレーを起動しました")


SYNC_EVERY = timedelta(minutes=30)  # 投稿キューを読みに行く間隔


def try_sync() -> None:
    try:
        import sync
        sync.sync(verbose=False)
    except Exception as e:  # 取り込みの失敗でリレーを止めない
        print(f"キューの取り込みに失敗: {e}")


def wait_until(t: datetime) -> None:
    """t まで待つ。待っている間も30分ごとに投稿キューを取り込む"""
    while True:
        left = (t - datetime.now(JST)).total_seconds()
        if left <= 0:
            return
        time.sleep(min(left, SYNC_EVERY.total_seconds()))
        if t - datetime.now(JST) > timedelta(minutes=2):
            try_sync()


def run_relay() -> int:
    start = datetime.now(JST)
    try_sync()
    deadline = start + RUN_BUDGET
    handled: set = set()
    while True:
        now = datetime.now(JST)
        nxt = next_slot(now, handled)
        if nxt is None or nxt[2] > deadline:
            if nxt:
                print(f"次の投稿は {nxt[0]} {nxt[2]:%H:%M:%S}。{deadline:%H:%M} にリレーします")
            wait_until(deadline)
            relaunch()
            return 0
        date_str, hour, t = nxt
        print(f"次の投稿: {date_str} {hour}時台 → {t:%H:%M:%S} に投稿予定")
        wait_until(t)
        if not already_handled(date_str, hour):
            try:
                post_slot(date_str, hour, dry_run=False)
            except Exception as e:  # 1つの枠の失敗でリレーを止めない
                print(f"{date_str} {hour}時台でエラー: {e}")
            if hour == RESEARCH_AFTER and dispatch("research.yml"):
                print("毎日のリサーチを起動しました")
        handled.add((date_str, hour))


def main() -> int:
    test_slot = os.environ.get("TEST_SLOT", "").strip()
    if test_slot and test_slot != "none":
        # 手動テスト：指定した枠をすぐに処理する（リレーはしない）
        date_str = os.environ.get("POST_DATE", "").strip() or f"{datetime.now(JST):%Y-%m-%d}"
        post_slot(date_str, int(test_slot), dry_run=env_true("DRY_RUN"))
        return 0
    return run_relay()


if __name__ == "__main__":
    sys.exit(main())
