"""Turn a reply into text a Russian voice can read: no markdown, digits and Latin letters spelled out.

Silero silently skips digits and Latin letters, so anything left unconverted would just vanish from speech."""

import re
from num2words import num2words

KNOWN = {"claude": "клод", "t3": "тэ три", "iphone": "айфон", "ios": "ай-о-эс", "chatgpt": "чат джи-пи-ти",
         "openai": "оупен эй-ай", "github": "гитхаб", "wi-fi": "вай-фай", "wifi": "вай-фай", "bluetooth": "блютус",
         "marshall": "маршалл", "google": "гугл", "telegram": "телеграм", "todoist": "тудуист", "siri": "сири",
         "apple": "эппл", "whisper": "виспер", "code": "код", "mac": "мак", "ok": "окей", "opus": "опус"}
MULTI = {"sch": "ш", "sh": "ш", "ch": "ч", "th": "т", "ph": "ф", "ck": "к", "oo": "у", "ee": "и", "ea": "и", "qu": "кв"}
ONE = dict(zip("abcdefghijklmnopqrstuvwxyz",
               ["а", "б", "к", "д", "е", "ф", "г", "х", "и", "дж", "к", "л", "м", "н", "о", "п", "к", "р", "с", "т",
                "у", "в", "в", "кс", "и", "з"]))


def _latin(m: re.Match) -> str:
    w = m.group().lower()
    if w in KNOWN:
        return KNOWN[w]
    w = re.sub("|".join(MULTI), lambda x: MULTI[x.group()], w)
    return "".join(ONE.get(c, c) for c in w)


def _number(m: re.Match) -> str:
    try:
        return num2words(float(m.group().replace(",", ".")) if re.search("[.,]", m.group()) else int(m.group()), lang="ru")
    except Exception:
        return m.group()


def speakable(text: str) -> str:
    text = re.sub(r"```.*?(```|$)", " код пропускаю. ", text, flags=re.S)
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", "ссылка", text)
    text = re.sub(r"`[^`]*`", lambda m: m.group()[1:-1] if len(m.group()) > 4 else "", text)
    text = re.sub(r"^\s*(?:[-*•]|#+|\d+\.)\s+", "", text, flags=re.M)
    text = re.sub(r"[*_#|>]", "", text)
    text = text.replace("%", " процентов").replace("°C", " градусов").replace("°", " градусов").replace("&", " и ")
    text = re.sub(r"\b(?:" + "|".join(map(re.escape, KNOWN)) + r")\b", _latin, text, flags=re.I)
    text = re.sub(r"(\d{1,2}):(\d{2})\b", r"\1 \2", text)
    text = re.sub(r"\d+(?:[.,]\d+)?", _number, text)
    text = re.sub(r"[A-Za-z]+", _latin, text)
    return re.sub(r"\s+([,.!?])", r"\1", re.sub(r"\s+", " ", text)).strip()
