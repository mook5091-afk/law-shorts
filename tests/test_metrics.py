import datetime as dt

from shorts import metrics as M
from shorts.main import build_texts

NOW = dt.datetime(2026, 12, 24, 9, 0, tzinfo=M.KST)


def row(pid, yt="", ig="", t="2026-11-20 16:00:00", fmt="quiz"):
    r = [""] * 12
    r[M.C_ID], r[M.C_TITLE], r[M.C_YT], r[M.C_IG], r[M.C_TIME], r[M.C_FMT] = pid, "t", yt, ig, t, fmt
    return r


def test_link_parsing_and_injection_guard():
    assert M.yt_video_id("https://youtube.com/shorts/-k5ZRgrTJo0") == "-k5ZRgrTJo0"
    assert M.yt_video_id("https://youtube.com/shorts/abc") is None
    assert M.ig_shortcode("https://www.instagram.com/reel/Df3wO2RAH-j/") == "Df3wO2RAH-j"
    assert M.ig_shortcode("https://www.instagram.com/reel/../../me?x=1") is None
    assert M.safe_cell("=IMPORTXML(1)") == "'=IMPORTXML(1)" and M.safe_cell(3) == 3


def test_collect_dedups_and_groups_same_file():
    rows = [["포스트ID"], row("A", "https://youtube.com/shorts/AAAAAAAAAAA", "https://www.instagram.com/reel/Xy1_z/"),
            row("A", "https://youtube.com/shorts/AAAAAAAAAAA"), row("B", fmt="en:quiz",
                                                                     ig="https://www.instagram.com/reel/Qw2abcd/")]
    posts = M.collect_posts(rows, {"published": []})
    assert [(p["id"], p["platform"]) for p in posts] == [("A", "youtube"), ("A", "instagram"), ("B", "instagram")]
    assert posts[0]["group"] == posts[1]["group"] and posts[2]["lang"] == "en"


def test_ig_view_pct_uses_youtube_duration_and_summary_skips_young_posts():
    old, new = M.parse_time("2026-12-01 10:00:00"), M.parse_time("2026-12-22 10:00:00")
    posts = [
        {"group": "g1", "platform": "youtube", "format": "quiz", "posted": old, "views": 100, "duration": 40,
         "view_pct": 50.0},
        {"group": "g1", "platform": "instagram", "format": "quiz", "posted": old, "views": 300, "avg_watch_sec": 10},
        {"group": "g2", "platform": "instagram", "format": "quiz", "posted": new, "views": 9999},
    ]
    M.fill_ig_view_pct(posts)
    assert posts[1]["view_pct"] == 25.0
    table = M.summarize(posts, NOW, 7)
    assert ["플랫폼 전체", "instagram", "전체", 1, 300, 25.0, 1] in table  # 2일 된 영상은 제외


def test_platform_texts_differ_and_keep_disclaimer():
    case = {"court": "대법원", "date": "2024. 12. 19.", "case_no": "0000다0000", "title": "t", "holding": "h"}
    script = {"caption": "c", "youtube_title": "y", "hashtags": ["#임금"]}
    t = build_texts(case, script)
    assert "#Shorts" in t["yt_desc"] and "#릴스" in t["ig_caption"] and "#Shorts" not in t["tiktok_caption"]
    assert all("법률자문" in t[k] for k in ("ig_caption", "yt_desc", "tiktok_caption"))


def test_promo_only_when_set_and_sanitized():
    from shorts.config import clean_promo
    case = {"court": "대법원", "date": "2024. 12. 19.", "case_no": "0000다0000", "title": "t", "holding": "h"}
    script = {"caption": "c", "youtube_title": "y", "hashtags": ["#임금"]}
    assert "👉" not in "".join(build_texts(case, script).values())
    t = build_texts(case, script, "계산기는 프로필 링크")
    assert all("👉 계산기는 프로필 링크" in t[k] for k in ("ig_caption", "yt_desc", "tiktok_caption"))
    assert clean_promo("a\n\n<script>b\x00") == "a scriptb" and len(clean_promo("가" * 500)) == 150


class _Req:
    def __init__(self, v):
        self.v = v

    def execute(self):
        return self.v


class _FakeGoogle:
    """토큰(ko/en)에 따라 다른 채널을 돌려주는 가짜 API."""
    queried: list = []

    def __init__(self, token):
        self.token = token

    def videos(self):
        return self

    def channels(self):
        return self

    def reports(self):
        return self

    def list(self, part, id=None, mine=False, maxResults=None):
        if mine:
            return _Req({"items": [{"id": f"CH_{self.token}", "snippet": {"title": self.token}}]})
        return _Req({"items": [{"id": v, "snippet": {"channelId": "CH_ko" if v[0] == "K" else "CH_en",
                                                     "channelTitle": "ko" if v[0] == "K" else "en"},
                                "statistics": {"viewCount": "10"}, "contentDetails": {"duration": "PT40S"}}
                               for v in id.split(",")]})

    def query(self, filters, **_):
        self.queried.append((self.token, filters))
        vid = filters.split("==")[1]
        return _Req({"columnHeaders": [{"name": "video"}, {"name": "averageViewDuration"},
                                       {"name": "averageViewPercentage"}], "rows": [[vid, 20, 50.0]]})


def _run_fake(monkeypatch, en_token):
    import googleapiclient.discovery as D

    from shorts.config import Settings
    _FakeGoogle.queried = []
    monkeypatch.setattr(M, "google_credentials", lambda s, t="": t or s.yt_refresh_token)
    monkeypatch.setattr(D, "build", lambda *a, credentials, **k: _FakeGoogle(credentials))
    s = Settings()
    s.yt_refresh_token, s.yt_refresh_token_en = "ko", en_token
    posts = [{"platform": "youtube", "key": k * 11, "format": "quiz", "group": k,
              "posted": M.parse_time("2026-12-01")} for k in "KE"]
    notes = []
    M.fetch_youtube(s, posts, notes)
    return posts, notes


def test_each_channel_uses_its_own_token(monkeypatch):
    posts, _ = _run_fake(monkeypatch, "en")
    assert _FakeGoogle.queried == [("ko", "video==" + "K" * 11), ("en", "video==" + "E" * 11)]
    assert [p["view_pct"] for p in posts] == [50.0, 50.0]
    assert {tuple(r[:3]) for r in M.summarize(posts, NOW, 7)} >= {("채널별", "youtube", "ko"), ("채널별", "youtube", "en")}


def test_unconnected_channel_keeps_views_and_is_reported(monkeypatch):
    posts, notes = _run_fake(monkeypatch, "")
    assert posts[1]["views"] == 10 and posts[1].get("view_pct") is None
    assert any("'en'은 토큰이 없어" in n for n in notes)
    posts, notes = _run_fake(monkeypatch, "ko")  # 같은 채널로 두 번 발급한 실수
    assert any("이미 연결된 채널" in n for n in notes)
