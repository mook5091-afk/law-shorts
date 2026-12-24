"""설정: 모든 키는 환경변수(= GitHub Secrets/Variables)에서만 읽는다. 코드에 키를 넣지 말 것."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "output"

DISCLAIMER = "AI 각색 교육용 콘텐츠 · 법률자문 아님"
DISCLAIMER_NARRATION = "이 영상은 AI가 각색한 교육용 콘텐츠이며, 법률자문이 아닙니다."


def _env(name: str, default: str = "") -> str:
    # GitHub Actions는 등록 안 된 vars를 빈 문자열로 넘기므로, 빈 값도 '미설정'으로 보고 기본값 사용
    return os.environ.get(name, "").strip() or default


def _flag(name: str, default: bool = False) -> bool:
    v = _env(name)
    if not v:
        return default
    return v.lower() in {"1", "true", "yes", "on"}


def clean_promo(text: str) -> str:
    """상품 안내 문구 정리: 한 줄·150자 이내, 제어문자와 <>(유튜브 설명란에서 거부됨·태그 주입) 제거."""
    text = "".join(" " if c.isspace() else c for c in text if c.isspace() or c.isprintable())
    return " ".join(text.replace("<", "").replace(">", "").split())[:150]


@dataclass
class Settings:
    gemini_api_key: str = field(default_factory=lambda: _env("GEMINI_API_KEY"))
    gemini_model: str = field(default_factory=lambda: _env("GEMINI_MODEL", "gemini-2.5-flash"))
    tts_voice: str = field(default_factory=lambda: _env("TTS_VOICE", "ko-KR-SunHiNeural"))
    tts_rate: str = field(default_factory=lambda: _env("TTS_RATE", "+8%"))

    # 업로드 on/off: Variables로 명시하지 않으면 '토큰이 등록돼 있으면 자동 on'
    enable_instagram: bool = field(default_factory=lambda: _flag(
        "ENABLE_INSTAGRAM", bool(_env("IG_USER_ID") and _env("IG_ACCESS_TOKEN"))))
    ig_user_id: str = field(default_factory=lambda: _env("IG_USER_ID"))
    ig_access_token: str = field(default_factory=lambda: _env("IG_ACCESS_TOKEN"))
    ig_graph_version: str = field(default_factory=lambda: _env("IG_GRAPH_VERSION", "v21.0"))

    enable_youtube: bool = field(default_factory=lambda: _flag(
        "ENABLE_YOUTUBE", bool(_env("YT_CLIENT_ID") and _env("YT_CLIENT_SECRET") and _env("YT_REFRESH_TOKEN"))))
    yt_client_id: str = field(default_factory=lambda: _env("YT_CLIENT_ID"))
    yt_client_secret: str = field(default_factory=lambda: _env("YT_CLIENT_SECRET"))
    yt_refresh_token: str = field(default_factory=lambda: _env("YT_REFRESH_TOKEN"))
    # (선택) 두 번째 채널(영어) 통계용 토큰. 업로드에는 쓰지 않고 성과 수집에서 읽기만 한다
    yt_refresh_token_en: str = field(default_factory=lambda: _env("YT_REFRESH_TOKEN_EN"))
    yt_privacy: str = field(default_factory=lambda: _env("YT_PRIVACY", "public"))

    # 캡션에 넣을 상품 안내 한 줄(비우면 넣지 않음). 프로필에 링크를 건 뒤에 켤 것
    promo_text: str = field(default_factory=lambda: clean_promo(_env("PROMO_TEXT")))

    telegram_bot_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN"))
    telegram_chat_id: str = field(default_factory=lambda: _env("TELEGRAM_CHAT_ID"))

    font_path: str = field(default_factory=lambda: _env("FONT_PATH"))

    def secret_values(self) -> list[str]:
        """로그/알림에서 가려야 할 비밀값 목록."""
        vals = [
            self.gemini_api_key, self.ig_access_token, self.yt_client_secret,
            self.yt_refresh_token, self.yt_refresh_token_en, self.telegram_bot_token,
        ]
        return [v for v in vals if len(v) >= 6]


def redact(text: str, settings: Settings) -> str:
    for s in settings.secret_values():
        text = text.replace(s, "***")
    return text
