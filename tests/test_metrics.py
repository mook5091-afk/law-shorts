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
