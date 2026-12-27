from __future__ import annotations

import re
from functools import lru_cache

from bs4 import BeautifulSoup


DEFAULT_TOPIC_TAGS = ("warma", "怒九笑")


def collapse_blank_lines(text: str) -> str:
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    raw = remove_weibo_private_chars(raw)
    raw = re.sub(r"[\t\f\v]+", " ", raw)
    raw = re.sub(r"[ \u3000]{3,}", "  ", raw)
    raw = re.sub(r" *\n *", "\n", raw)
    raw = re.sub(r"\n{3,}", "\n\n", raw)
    return raw.strip()


def remove_weibo_private_chars(text: str) -> str:
    """Remove icon-font/private-use chars that render as tofu squares."""
    raw = str(text or "")
    raw = re.sub(r"[\u200b-\u200f\u202a-\u202e\ufeff]", "", raw)
    raw = raw.replace("\ufe0f", "")
    raw = raw.replace("\ufffc", "")
    return re.sub(r"[\ue000-\uf8ff]", "", raw)


def normalize_weibo_text(text: str, preserve_newlines: bool = False) -> str:
    raw = collapse_blank_lines(text)
    if preserve_newlines:
        return raw
    return re.sub(r"\s+", " ", raw).strip()


def strip_html_text(text: str, preserve_newlines: bool = False) -> str:
    if not text:
        return ""
    if "<" not in text and "&" not in text:
        return normalize_weibo_text(text, preserve_newlines=preserve_newlines)
    try:
        soup = BeautifulSoup(text, "lxml")
    except Exception:
        soup = BeautifulSoup(text, "html.parser")
    # Keep the topic identity before icon/span markup loses the word 超话.
    for anchor in soup.find_all("a"):
        href = str(anchor.get("href") or "")
        label = normalize_weibo_text(anchor.get_text("", strip=True))
        if label and ("100808" in href or "huati.weibo.com" in href):
            if label.startswith(("#", "＃")) and label.endswith(("#", "＃")):
                anchor.replace_with(label)
            else:
                name = re.sub(r"(?:\[超[话話]\]|超[话話])$", "", label).strip(" #＃")
                anchor.replace_with(f"#{name}[超话]#" if name else "")
    for img in soup.find_all("img"):
        img.replace_with(str(img.get("alt") or ""))
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for node in soup.find_all(["p", "div", "li"]):
        node.append("\n")
    return normalize_weibo_text(soup.get_text(), preserve_newlines=preserve_newlines)


_MARK = r"(?:\[[ \t]*超[话話][ \t]*\]|【[ \t]*超[话話][ \t]*】|[（(][ \t]*超[话話][ \t]*[）)])"
# Match wrapped and incompletely closed badges before a later hashtag can
# accidentally be treated as their closing delimiter.
_LOOSE_BADGE = re.compile(rf"(?<!\S)[#＃][\w·.-]{{1,48}}[ \t]*{_MARK}(?![ \t]*[#＃])")
_DOUBLE_HASH = re.compile(r"[#＃]{2}[^#＃\n]{1,140}[#＃]{2}")
# Keep URL fragments and standalone hashes intact. A pair cannot cross a line.
_HASHTAG = re.compile(
    r"(?P<url>https?://[^\s#＃]+(?:#[^\s#＃]+)?)"
    r"|(?!(?<=[Cc])[#＃]\s)[#＃](?!\d+\s+[^#＃\s])(?P<label>[^#＃\n]{1,140})[#＃]"
    rf"(?:{_MARK}|超[话話](?!\w))?", re.I,
)
# An explicit badge can lose the hash on either side. Plain mentions need
# word boundaries so that an ordinary sentence about a topic stays intact.
_BADGE = re.compile(rf"(?<![\w@])[#＃]?[\w·.-]{{1,48}}[ \t]*{_MARK}[#＃]?")
_BARE_TOPIC = re.compile(
    r"(?<![\w@])(?!(?:我|你|他|她|在|去|这个|那个|喜欢|来自|欢迎|进入|逛|发到))"
    r"[\w·.-]{1,16}(?<!这个)(?<!那个)(?<!一个)(?<!的)超[话話](?=$|\s|[，,、。！!（(])"
)


@lru_cache(maxsize=16)
def _named_topic(names):
    labels = "|".join(re.escape(n) for n in names if n)
    return re.compile(rf"[#＃]?(?:{labels})[ \t]*(?:{_MARK}|超[话話])[#＃]?", re.I)


def _without_hashtag(match: re.Match) -> str:
    if match["url"]:
        return match[0]
    label = match["label"].strip()
    if not label:
        return match[0]
    return " "


def clean_topic_tags(
    text: str,
    topic_names: list[str] | tuple[str, ...] | None = None,
    preserve_newlines: bool = False,
    *,
    post_body: bool = True,
) -> str:
    """Clean display text only. The raw post still supplies activity and birthday tags."""
    raw = normalize_weibo_text(text, preserve_newlines=True)
    if not raw or not any(c in raw for c in ("#", "＃", "超话", "超話")):
        return raw if preserve_newlines else re.sub(r"\s+", " ", raw)
    if post_body:
        if raw.startswith(("##", "＃＃")):
            raw = _DOUBLE_HASH.sub(" ", raw, count=1)
        raw = _LOOSE_BADGE.sub(" ", raw)
        raw = _HASHTAG.sub(_without_hashtag, raw)
    if "超话" in raw or "超話" in raw:
        names = tuple(str(n).strip() for n in (topic_names or DEFAULT_TOPIC_TAGS) if str(n or "").strip())
        if names:
            raw = _named_topic(names).sub(" ", raw)
        if post_body:
            raw = _BADGE.sub(" ", raw)
            raw = _BARE_TOPIC.sub(" ", raw)
    return normalize_weibo_text(re.sub(r"[ \u3000]{2,}", " ", raw), preserve_newlines=preserve_newlines)


def convert_weibo_emoji(text: str) -> str:
    return re.sub(r"\[([^\[\]]{1,24})\]", "(｡･ω･｡)", str(text or ""))


def clean_post_text(text: str, raw_content: str = "") -> str:
    """Repair an old orphaned topic label only when the raw source proves it."""
    cleaned = clean_topic_tags(text, preserve_newlines=True)
    if "\n" not in cleaned or not raw_content or not str(raw_content).lstrip().startswith(("#", "＃")):
        return cleaned
    raw = normalize_weibo_text(raw_content, preserve_newlines=True)
    # Some legacy caches stored the text of the leading anchor on its own line.
    # Only remove that line when the raw post actually starts with the rest.
    original = cleaned
    body = None
    while "\n" in cleaned:
        tag = _HASHTAG.match(raw)
        if not tag or tag["url"]:
            break
        name = re.sub(rf"(?:{_MARK}|超[话話])$", "", tag["label"].strip()).strip()
        first, rest = cleaned.split("\n", 1)
        if first.strip().casefold() != name.casefold():
            break
        if body is None:
            body = clean_topic_tags(raw, preserve_newlines=True)
        if body.startswith(cleaned):
            break
        cleaned = rest.lstrip()
        raw = raw[tag.end():].lstrip()
        if cleaned and normalize_weibo_text(body).startswith(normalize_weibo_text(cleaned)[:30]):
            return cleaned
    return original
