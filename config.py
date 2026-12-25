import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

ENV_FILE = Path(__file__).with_name(".env")


@dataclass(frozen=True, repr=False)
class Settings:
    telegram_token: str
    zai_key: str
    tavily_key: str
    model: str
    admin_id: int | None = None
    admin_username: str = ""


def load_settings() -> Settings:
    load_dotenv(ENV_FILE, interpolate=False)
    keys = ("TELEGRAM_BOT_TOKEN", "ZAI_API_KEY", "TAVILY_API_KEY")
    missing = [key for key in keys if not os.getenv(key, "").strip()]
    if missing:
        raise SystemExit("أضف القيم التالية إلى ملف .env ثم أعد التشغيل\n" + ", ".join(missing))

    admin = os.getenv("ADMIN_ID", "").strip()
    if admin and not (admin.isascii() and admin.isdecimal() and len(admin) <= 16
                      and 0 < int(admin) < 2**52):
        raise SystemExit("استخدم رقم حساب تلغرام من /myid في ADMIN_ID أو اترك الحقل فارغًا.")

    return Settings(
        telegram_token=os.environ["TELEGRAM_BOT_TOKEN"].strip(),
        zai_key=os.environ["ZAI_API_KEY"].strip(),
        tavily_key=os.environ["TAVILY_API_KEY"].strip(),
        model=os.getenv("ZAI_MODEL", "").strip() or "glm-5.3-flash",
        admin_id=int(admin) if admin else None,
        admin_username=os.getenv("ADMIN_USERNAME", "").strip().lstrip("@"),
    )
