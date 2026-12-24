"""플랫폼별 성과 비교(배포 다각화 실험용).

숏폼로그 시트(회사 PC + 클라우드 백업)와 data/state.json에 기록된 유튜브·인스타 링크를 모아
조회수와 '평균 시청률(%)'을 수집하고, 같은 시트의 '성과비교'(영상별)·'성과요약'(플랫폼·형식별) 탭에 쓴다.

  python -m shorts.metrics            # 수집 + 시트 기록
  python -m shorts.metrics --dry-run  # 수집만 하고 결과를 출력(시트에 쓰지 않음)

비교 원칙(공정한 비교를 위해):
- 게시 후 MIN_AGE_DAYS(기본 7일)가 지난 영상만 요약에 넣는다. 갓 올린 영상은 숫자가 아직 자라는 중이다.
- 플랫폼마다 '완료율' 정의가 달라서, 공통으로 계산할 수 있는 '평균 시청률 = 평균 시청시간 ÷ 영상 길이'로 맞춘다.
  · 유튜브: YouTube Analytics API의 averageViewPercentage
  · 인스타: ig_reels_avg_watch_time ÷ 같은 줄(같은 파일)의 유튜브 영상 길이
- 조회수는 평균이 아니라 중앙값으로 요약한다(영상 하나가 터지면 평균이 왜곡됨).

보안: 링크에서 꺼낸 ID는 정규식으로 검증한 뒤에만 API 주소에 넣는다(주입 방지).
시트에는 RAW로 쓰고, =,+,-,@로 시작하는 문자열 앞에 '를 붙여 수식 주입을 막는다.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import statistics
import sys
import traceback

import requests

from .config import Settings, _env, redact
from .notify import notify_failure
from .publish import google_credentials

KST = dt.timezone(dt.timedelta(hours=9))
LOG_TAB = "숏폼로그"
DETAIL_TAB = "성과비교"
SUMMARY_TAB = "성과요약"
# 숏폼로그 열: 포스트ID,제목,블로그URL,테마,영상파일,YouTube,Instagram,상태,처리시각,비고,Threads,형식
C_ID, C_TITLE, C_YT, C_IG, C_TIME, C_FMT = 0, 1, 5, 6, 8, 11

YT_RE = re.compile(r"(?:shorts/|watch\?v=|youtu\.be/)([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])")
IG_RE = re.compile(r"instagram\.com/(?:reel|reels|p)/([A-Za-z0-9_-]{5,40})")
IG_ID_RE = re.compile(r"^\d{5,30}$")
IG_METRICS = ["views", "reach", "likes", "comments", "shares", "saved", "ig_reels_avg_watch_time"]

DETAIL_HEADER = ["포스트ID", "제목", "형식", "언어", "플랫폼", "채널", "링크", "게시일", "경과일",
                 "조회수", "평균시청률(%)", "평균시청시간(초)", "좋아요", "댓글", "공유", "저장",
                 "영상길이(초)", "수집시각"]


class Idle(Exception):
    pass


# ---------- 링크 해석(순수 함수, 테스트 대상) ----------
def yt_video_id(url: str) -> str | None:
    m = YT_RE.search(url or "")
    return m.group(1) if m else None


def ig_shortcode(url: str) -> str | None:
    m = IG_RE.search(url or "")
    return m.group(1) if m else None


def parse_time(s: str) -> dt.datetime | None:
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt).replace(tzinfo=KST)
        except ValueError:
            pass
    return None


def _cell(row: list[str], i: int) -> str:
    return row[i].strip() if i < len(row) and row[i] else ""


def collect_posts(log_rows: list[list[str]], state: dict) -> list[dict]:
    """숏폼로그 + state.json에서 '한 영상 파일'(=한 줄) 단위로 게시물을 모은다.

    같은 줄의 유튜브·인스타는 같은 파일이므로 group 키로 묶어 영상 길이를 공유한다.
    """
    posts: list[dict] = []
    seen: set[tuple[str, str]] = set()

    def add(group, pid, title, fmt, when, platform, url, key):
        if not key or (platform, key) in seen:
            return
        seen.add((platform, key))
        posts.append({"group": group, "id": pid, "title": title, "format": fmt or "-",
                      "lang": "en" if fmt.startswith("en:") else "ko",
                      "platform": platform, "url": url, "key": key, "posted": when})

    for i, r in enumerate(log_rows):
        pid = _cell(r, C_ID)
        if not pid or pid == "포스트ID":
            continue
        fmt, when = _cell(r, C_FMT), parse_time(_cell(r, C_TIME))
        yt, ig = _cell(r, C_YT), _cell(r, C_IG)
        add(f"log{i}", pid, _cell(r, C_TITLE), fmt, when, "youtube", yt, yt_video_id(yt))
        add(f"log{i}", pid, _cell(r, C_TITLE), fmt, when, "instagram", ig, ig_shortcode(ig))

    for p in state.get("published", []):
        urls = p.get("urls") or {}
        when = parse_time(p.get("date", ""))
        g = f"case:{p.get('id', '')}"
        add(g, p.get("id", ""), p.get("title", ""), "case", when, "youtube",
            urls.get("youtube", ""), yt_video_id(urls.get("youtube", "")))
        add(g, p.get("id", ""), p.get("title", ""), "case", when, "instagram",
            urls.get("instagram", ""), ig_shortcode(urls.get("instagram", "")))
    return posts


def fill_ig_view_pct(posts: list[dict]) -> None:
    """인스타 평균 시청률 = 평균 시청시간 ÷ 같은 파일(같은 줄)의 유튜브 영상 길이."""
    dur = {p["group"]: p.get("duration") for p in posts if p["platform"] == "youtube" and p.get("duration")}
    for p in posts:
        if p["platform"] != "instagram":
            continue
        d = p.get("duration") or dur.get(p["group"])
        p["duration"] = d
        w = p.get("avg_watch_sec")
        if d and w is not None:
            p["view_pct"] = round(min(w / d * 100, 999), 1)


def summarize(posts: list[dict], now: dt.datetime, min_age_days: int) -> list[list]:
    """플랫폼별, 플랫폼×형식별 요약 표(게시 후 min_age_days 지난 영상만)."""
    ripe = [p for p in posts if p.get("posted") and (now - p["posted"]).days >= min_age_days
            and p.get("views") is not None]
    header = ["구분", "플랫폼", "형식/채널", "영상 수", "조회수 중앙값", "평균시청률 평균(%)", "시청률 있는 영상 수"]
    out: list[list] = [header]

    def row(label, plat, fmt, items):
        views = [p["views"] for p in items]
        pcts = [p["view_pct"] for p in items if p.get("view_pct") is not None]
        return [label, plat, fmt, len(items), int(statistics.median(views)) if views else "",
                round(statistics.mean(pcts), 1) if pcts else "", len(pcts)]

    for plat in ("youtube", "instagram"):
        items = [p for p in ripe if p["platform"] == plat]
        if items:
            out.append(row("플랫폼 전체", plat, "전체", items))
    # 한국어·영어 채널은 시청자가 달라 섞으면 비교가 왜곡되므로 채널별로도 나눈다
    for ch in sorted({p["channel"] for p in ripe if p.get("channel")}):
        out.append(row("채널별", "youtube", ch, [p for p in ripe if p.get("channel") == ch]))
    fmts = sorted({p["format"] for p in ripe})
    for plat in ("youtube", "instagram"):
        for f in fmts:
            items = [p for p in ripe if p["platform"] == plat and p["format"] == f]
            if items:
                out.append(row("형식별", plat, f, items))
    return out


def safe_cell(v):
    """시트 수식 주입 방지: =,+,-,@ 로 시작하는 문자열은 글자로 고정."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@"):
        return "'" + v
    return "" if v is None else v


# ---------- 유튜브 ----------
def _iso_duration_sec(s: str) -> int | None:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s or "")
    if not m:
        return None
    d, h, mi, se = (int(x or 0) for x in m.groups())
    return d * 86400 + h * 3600 + mi * 60 + se


def _yt_error(e: Exception) -> str:
    status = getattr(e, "status_code", None)
    return f"HTTP {status}" if status else type(e).__name__  # 원문에는 토큰 정보가 섞일 수 있어 종류만 남김


def fetch_youtube(settings: Settings, posts: list[dict], notes: list[str]) -> None:
    """조회수는 모든 영상, 시청률은 '토큰이 연결된 채널'의 영상만 가져온다.

    Analytics API는 로그인한 채널 자신의 영상만 보여주므로, 채널마다 자기 토큰으로 따로 요청한다.
    """
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError

    items = [p for p in posts if p["platform"] == "youtube"]
    if not items:
        return
    by_id = {p["key"]: p for p in items}
    ids = list(by_id)
    try:
        yt = build("youtube", "v3", credentials=google_credentials(settings), cache_discovery=False)
        for i in range(0, len(ids), 50):
            res = yt.videos().list(part="snippet,statistics,contentDetails", id=",".join(ids[i:i + 50]),
                                   maxResults=50).execute()
            for v in res.get("items", []):
                p = by_id.get(v["id"])
                if not p:
                    continue
                st, sn = v.get("statistics", {}), v.get("snippet", {})
                p["channel_id"], p["channel"] = sn.get("channelId", ""), sn.get("channelTitle", "")
                p["views"] = int(st.get("viewCount", 0))
                p["likes"] = int(st.get("likeCount", 0)) if "likeCount" in st else None
                p["comments"] = int(st.get("commentCount", 0)) if "commentCount" in st else None
                p["duration"] = _iso_duration_sec(v.get("contentDetails", {}).get("duration", ""))
    except (HttpError, GoogleAuthError) as e:
        notes.append(f"유튜브 조회수 조회 실패(토큰에 youtube.readonly 권한 필요): {_yt_error(e)}")
        return

    connected: set[str] = set()
    for name, token in (("YT_REFRESH_TOKEN", settings.yt_refresh_token),
                        ("YT_REFRESH_TOKEN_EN", settings.yt_refresh_token_en)):
        if not token:
            continue
        try:
            creds = google_credentials(settings, token)
            me = build("youtube", "v3", credentials=creds, cache_discovery=False
                       ).channels().list(part="snippet", mine=True).execute().get("items", [])
            if not me:
                notes.append(f"{name}: 연결된 유튜브 채널이 없음")
                continue
            cid, title = me[0]["id"], me[0].get("snippet", {}).get("title", "")
            if cid in connected:
                notes.append(f"{name}: 이미 연결된 채널({title})과 같음 — 다른 채널을 골라 다시 발급하세요")
                continue
            connected.add(cid)
            notes.append(f"{name} → 채널 '{title}'")
            _fetch_view_pct(build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False),
                            {k: p for k, p in by_id.items() if p.get("channel_id") == cid})
        except (HttpError, GoogleAuthError) as e:  # 한 채널 실패가 다른 채널을 막지 않게
            notes.append(f"{name}: 시청률 조회 실패(yt-analytics.readonly 권한 필요): {_yt_error(e)}")
    for title in sorted({p.get("channel") or "?" for p in items
                         if p.get("channel_id") and p["channel_id"] not in connected}):
        notes.append(f"채널 '{title}'은 토큰이 없어 시청률을 비움(조회수만 수집)")


def _fetch_view_pct(ya, by_id: dict[str, dict]) -> None:
    ids = list(by_id)
    today = dt.datetime.now(KST).date().isoformat()
    for i in range(0, len(ids), 200):
        res = ya.reports().query(
            ids="channel==MINE", startDate="2020-01-01", endDate=today,
            metrics="views,averageViewDuration,averageViewPercentage", dimensions="video",
            filters="video==" + ",".join(ids[i:i + 200]), maxResults=200).execute()
        cols = [c["name"] for c in res.get("columnHeaders", [])]
        for r in res.get("rows", []):
            rec = dict(zip(cols, r))
            p = by_id.get(rec.get("video"))
            if p:
                p["avg_watch_sec"] = rec.get("averageViewDuration")
                p["view_pct"] = round(float(rec.get("averageViewPercentage", 0)), 1)


# ---------- 인스타그램 ----------
def _ig_shortcode_map(settings: Settings, base: str, auth: dict, max_pages: int = 20) -> dict[str, str]:
    """내 계정 미디어 목록에서 shortcode → media id 매핑."""
    out: dict[str, str] = {}
    url = f"{base}/{settings.ig_user_id}/media"
    params = {"fields": "id,shortcode,permalink", "limit": 100}
    for _ in range(max_pages):
        r = requests.get(url, headers=auth, params=params, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"IG 미디어 목록 HTTP {r.status_code}: {r.text[:200]}")
        j = r.json()
        for m in j.get("data", []):
            sc = m.get("shortcode") or ig_shortcode(m.get("permalink", ""))
            if sc and IG_ID_RE.match(str(m.get("id", ""))):
                out[sc] = m["id"]
        nxt = j.get("paging", {}).get("next")
        if not nxt or not nxt.startswith("https://graph.facebook.com/"):
            break
        url, params = nxt, None
    return out


def _ig_insights(base: str, auth: dict, media_id: str) -> dict:
    def get(metrics):
        r = requests.get(f"{base}/{media_id}/insights", headers=auth, timeout=30,
                         params={"metric": ",".join(metrics)})
        if r.status_code != 200:
            return None
        return {d["name"]: (d.get("values") or [{}])[0].get("value") for d in r.json().get("data", [])}

    got = get(IG_METRICS)
    if got is not None:
        return got
    out = {}  # 버전에 따라 지원하지 않는 지표가 있으면 하나씩 따로 요청
    for m in IG_METRICS:
        v = get([m])
        if v:
            out.update(v)
    return out


def fetch_instagram(settings: Settings, posts: list[dict], notes: list[str]) -> None:
    items = [p for p in posts if p["platform"] == "instagram"]
    if not items:
        return
    base = f"https://graph.facebook.com/{settings.ig_graph_version}"
    auth = {"Authorization": f"Bearer {settings.ig_access_token}"}
    try:
        codes = _ig_shortcode_map(settings, base, auth)
    except (RuntimeError, requests.RequestException) as e:
        notes.append(f"인스타 미디어 목록 조회 실패: {e}")
        return
    missing = 0
    for p in items:
        mid = codes.get(p["key"])
        if not mid:
            missing += 1
            continue
        ins = _ig_insights(base, auth, mid)
        p["views"] = ins.get("views") if ins.get("views") is not None else ins.get("reach")
        p["likes"], p["comments"] = ins.get("likes"), ins.get("comments")
        p["shares"], p["saved"] = ins.get("shares"), ins.get("saved")
        if ins.get("ig_reels_avg_watch_time") is not None:
            p["avg_watch_sec"] = round(ins["ig_reels_avg_watch_time"] / 1000, 1)  # ms → 초
    if missing:
        notes.append(f"인스타 링크 {missing}개는 연결된 계정의 게시물 목록에서 찾지 못함(다른 계정이거나 삭제됨)")


# ---------- 시트 쓰기 ----------
def _sheets(settings: Settings):
    from googleapiclient.discovery import build
    return build("sheets", "v4", credentials=google_credentials(settings), cache_discovery=False).spreadsheets()


def write_tab(settings: Settings, sheet_id: str, tab: str, rows: list[list]) -> None:
    sh = _sheets(settings)
    titles = {s["properties"]["title"] for s in sh.get(spreadsheetId=sheet_id).execute().get("sheets", [])}
    if tab not in titles:
        sh.batchUpdate(spreadsheetId=sheet_id, body={"requests": [{"addSheet": {"properties": {"title": tab}}}]}
                       ).execute()
    sh.values().clear(spreadsheetId=sheet_id, range=f"'{tab}'").execute()
    sh.values().update(spreadsheetId=sheet_id, range=f"'{tab}'!A1", valueInputOption="RAW",
                       body={"values": [[safe_cell(c) for c in r] for r in rows]}).execute()


def detail_rows(posts: list[dict], now: dt.datetime) -> list[list]:
    rows = [DETAIL_HEADER]
    stamp = now.strftime("%Y-%m-%d %H:%M")
    for p in sorted(posts, key=lambda x: (x.get("posted") or now), reverse=True):
        age = (now - p["posted"]).days if p.get("posted") else ""
        rows.append([p["id"], p["title"], p["format"], p["lang"], p["platform"], p.get("channel", ""), p["url"],
                     p["posted"].strftime("%Y-%m-%d") if p.get("posted") else "", age,
                     p.get("views"), p.get("view_pct"), p.get("avg_watch_sec"), p.get("likes"),
                     p.get("comments"), p.get("shares"), p.get("saved"), p.get("duration"), stamp])
    return rows


def _markdown(table: list[list]) -> str:
    if len(table) < 2:
        return "_요약할 영상이 아직 없습니다._\n"
    lines = ["| " + " | ".join(map(str, table[0])) + " |", "|" + "---|" * len(table[0])]
    lines += ["| " + " | ".join("" if c is None else str(c) for c in r) + " |" for r in table[1:]]
    return "\n".join(lines) + "\n"


def run(args, settings: Settings) -> int:
    from .cases import load_state

    sheet_id = _env("SHORTS_SHEET_ID")
    has_google = bool(settings.yt_client_id and settings.yt_client_secret and settings.yt_refresh_token)
    if not (sheet_id and has_google):
        raise Idle("설정 대기 중 — SHORTS_SHEET_ID / YT_* 필요")
    min_age = int(_env("METRICS_MIN_AGE_DAYS", "7"))
    now = dt.datetime.now(KST)

    from .backup import read_rows
    log_rows = read_rows(settings, sheet_id, f"{LOG_TAB}!A1:L2000")
    posts = collect_posts(log_rows, load_state())
    notes: list[str] = []
    fetch_youtube(settings, posts, notes)
    if settings.ig_user_id and settings.ig_access_token:
        fetch_instagram(settings, posts, notes)
    else:
        notes.append("인스타 토큰(IG_*) 없음 — 인스타 지표는 비움")
    fill_ig_view_pct(posts)

    summary = summarize(posts, now, min_age)
    report = (f"## 플랫폼별 성과 비교 (게시 {min_age}일 이상 지난 영상)\n\n" + _markdown(summary)
              + ("\n**참고**\n" + "\n".join(f"- {n}" for n in notes) + "\n" if notes else ""))
    print(report)
    if path := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(path, "a", encoding="utf-8") as f:
            f.write(report)
    if args.dry_run:
        print("[dry-run] 시트에 쓰지 않음")
        return 0
    write_tab(settings, sheet_id, DETAIL_TAB, detail_rows(posts, now))
    write_tab(settings, sheet_id, SUMMARY_TAB, summary + [[], ["수집시각", now.strftime("%Y-%m-%d %H:%M")]]
              + [["참고", n] for n in notes])
    print(f"[sheet] {DETAIL_TAB} {len(posts)}건 / {SUMMARY_TAB} {len(summary) - 1}줄 기록")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="플랫폼별 숏폼 성과 수집")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    settings = Settings()
    try:
        return run(args, settings)
    except Idle as e:
        print(f"[idle] {e}")
        return 0
    except Exception as e:
        tb = redact(traceback.format_exc(limit=5), settings)
        print(tb, file=sys.stderr)
        notify_failure(settings, "성과 수집 오류", f"{type(e).__name__}: {e}\n\n{tb[-1500:]}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
