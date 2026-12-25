"""Match a whole country request offline, using CLDR names in Arabic and English."""

import re
import unicodedata

from babel import Locale


def _normalize(text: str) -> str:
    # Decomposition also unifies the Arabic forms of alef with hamza or madda.
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c) and c != "ـ")
    return " ".join(text.replace("ة", "ه").replace("ى", "ي").split()).strip(" .،,؟?!")


_ENGLISH = Locale.parse("en").territories
_ARABIC = Locale.parse("ar").territories
# CLDR also includes region groups, testing locales and non-ISO territories.
_EXTRA = {"AC", "CP", "CQ", "DG", "EA", "EU", "EZ", "IC", "QO", "TA", "UN", "XA", "XB", "XK", "ZZ"}
_ALIASES = {
    "HU": ("المجر", "هنجاريا", "Magyarország"),
    "IT": ("Italia",),
    "RU": ("Россия",),
    "DE": ("Deutschland",),
    "AE": ("الإمارات", "إمارات", "دولة الإمارات العربية المتحدة", "UAE"),
    "SA": ("السعودية", "KSA"),
    "NL": ("Holland", "Nederland"),
    "US": ("أمريكا", "الولايات المتحدة الأمريكية", "USA"),
    "GB": ("بريطانيا", "UK", "Britain"),
    "TR": ("Turkey",),
    "PS": ("فلسطين", "Palestine"),
    "DK": ("الدنمارك",),
    "BY": ("بيلاروسيا",),
}
_BY_NAME = {
    _normalize(name): code
    for code, english in _ENGLISH.items()
    if len(code) == 2 and code not in _EXTRA
    for name in (english, _ARABIC.get(code), *_ALIASES.get(code, ())) if name
}


def country_for(question: str) -> str:
    """Keep detailed queries on the general path so no criteria are dropped."""
    name = re.sub(r"^(?:(?:ال)?منح(?:ه)?(?: دراسيه)?(?: في| الي)?|scholarships?(?: in| for)?) ",
                  "", _normalize(question))
    return _BY_NAME.get(name, "")


def country_name(code: str) -> str:
    code = code.upper()
    return _ENGLISH.get(code, "") if len(code) == 2 and code not in _EXTRA else ""
