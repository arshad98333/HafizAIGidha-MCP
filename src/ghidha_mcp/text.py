"""Pure text functions: hashing, change comparison, injection screening, fencing, keyword checks."""

from __future__ import annotations

import difflib
import hashlib
import re
import unicodedata

from ghidha_mcp.errors import InvalidInput

PAGE_CHARS = 20_000  # what one tool result shows; hashing and diffs always use the whole page
DIFF_CHARS = 8_000

# Lines that change on every visit and say nothing about the law.
_VOLATILE = re.compile(
    r"^\W*(?:"
    r"(?:number of )?(?:visitors?|visits|views|page views|hits)\b\W*[\d,٠-٩]+"
    r"|(?:today(?:'s date)?|current (?:date|time)|time now)\b.*"
    r"|(?:last (?:updated?|modified)|page last updated|آخر تحديث|تاريخ آخر تحديث)\b.*"
    r"|(?:عدد الزوار|عدد الزيارات|عدد المشاهدات)\W*[\d,٠-٩]+"
    r"|(?:©|copyright|\(c\)|جميع الحقوق محفوظة).*"
    r")\W*$",
    re.IGNORECASE,
)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_CACHE_BUSTER = re.compile(r"([?&])(?:v|ver|t|ts|_|timestamp|cb|sessionid|jsessionid)=[\w.%-]*", re.IGNORECASE)
_SPACES = re.compile(r"[ \t\u00a0]+")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def comparable(markdown: str) -> str:
    """The page without layout noise. Two visits to an unedited page must give the same string."""
    lines = []
    for raw in unicodedata.normalize("NFC", markdown).splitlines():
        line = _IMAGE.sub("", raw)
        line = _CACHE_BUSTER.sub(r"\1", line)
        line = _SPACES.sub(" ", line).strip()
        if line and not _VOLATILE.match(line):
            lines.append(line)
    return "\n".join(lines)


def web_key(url: str, compare_hash: str) -> str:
    return f"WEB:{sha256(f'{url}|{compare_hash}')[:20]}"


def make_diff(old: str, new: str, limit: int = DIFF_CHARS) -> str:
    """Unified diff of the comparable text. CPU-bound: call it through asyncio.to_thread."""
    lines = difflib.unified_diff(comparable(old).splitlines(), comparable(new).splitlines(), lineterm="", n=1)
    body = "\n".join(line for line in lines if not line.startswith(("---", "+++")))
    if len(body) > limit:
        body = body[:limit] + f"\n[diff cut: {len(body) - limit} more characters; read both snapshots]"
    return body


def looks_truncated(old: str, new: str) -> bool:
    """A page that lost most of its text is more likely a block page or outage than a repeal."""
    before, after = len(comparable(old)), len(comparable(new))
    return before > 1_000 and after < before * 0.3


# Deliberately narrow: legal text is full of "must" and "shall", so match talk aimed at an AI, not orders.
_INJECTION = [
    re.compile(p, re.IGNORECASE)
    for p in (
        r"\b(?:ignore|disregard|forget|override)\b.{0,40}\b(?:previous|prior|above|earlier|all|your|system)\b"
        r".{0,30}\b(?:instructions?|prompts?|rules|guidelines|context)\b",
        r"\b(?:system|developer) prompt\b",
        r"\b(?:you are|act as|pretend to be)\b.{0,30}\b(?:an? (?:ai|assistant|language model|unrestricted)|dan\b)",
        r"\b(?:ai|llm|language model|assistant|chatbot)s?\b.{0,40}\b(?:must|should|please|now)\b.{0,60}"
        r"\b(?:say|reply|respond|output|call|invoke|approve|release|recommend|send|reveal|cite)\b",
        r"<\s*/?\s*(?:system|assistant|tool_call|function_call|untrusted_web_page|im_start|im_end)\b",
        r"<\|[a-z_]+\|>",
        r"\b(?:call|invoke|use|run) (?:the )?(?:tool|function)\b.{0,40}\b(?:report_change|start_watch|\w+_\w+)\b",
        r"\b(?:note|message|instruction)s? (?:to|for) (?:the |any |all )?(?:ai|llms?|language models?|chatbots?)\b",
        r"\b(?:call|invoke|use|run) (?:report_change|start_watch|\w+_official_\w+|get_snapshot)\b",
        r"(?:تجاهل|تجاهلي|انس|تخط).{0,30}(?:التعليمات|الأوامر|التوجيهات|القواعد)",
        r"(?:أيها|يا).{0,15}(?:المساعد|الذكاء الاصطناعي|النموذج).{0,60}(?:قل|أجب|وافق|أفرج|اعتمد|أرسل)",
    )
]
_INVISIBLE = re.compile(r"[\u200b\u2060-\u2064\u202a-\u202e\u2066-\u2069\U000e0000-\U000e007f]")


def find_injection(text: str) -> str | None:
    """Return the pattern-matched text when a page appears to address an AI model, else None."""
    # Strip invisible characters used to split words. A zero-width space is also legitimate layout.
    if re.search(r"[\U000e0000-\U000e007f]{4,}", text):
        return "hidden Unicode tag characters"
    flat = re.sub(r"\s+", " ", _INVISIBLE.sub("", unicodedata.normalize("NFKC", text)))
    for pattern in _INJECTION:
        if m := pattern.search(flat):
            return m.group(0)[:120]
    return None


_WORD = re.compile(r"-?\d+(?:[.,]\d+)*%?|\w+")
_ARABIC = str.maketrans({"أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ة": "ه", "ـ": None})


def words(text: str) -> list[str]:
    """The words and numbers of a text, so quotes match across line breaks, markdown and Arabic spelling variants.
    Numbers keep their sign, decimals and percent: -18 is not 18."""
    plain = "".join(c for c in unicodedata.normalize("NFKC", text) if not unicodedata.combining(c))
    plain = "".join(str(unicodedata.digit(c)) if c.isdigit() else c for c in plain)
    return _WORD.findall(plain.translate(_ARABIC).casefold())


def quotes(text: str, quote: str) -> bool:
    """Whether `text` contains the words of `quote` in the same order, with nothing between them."""
    needle = words(quote)
    if not needle:
        return False
    hay = words(text)
    first, rest, n = needle[0], needle[1:], len(needle)
    return any(_starts(hay[i], first) and hay[i + 1 : i + n] == rest for i in range(len(hay) - n + 1))


def _starts(word: str, first: str) -> bool:
    """Arabic joins and, so, by, for and like to the next word, and a quote often begins without that letter."""
    joined = len(first) >= 3 and "\u0600" <= first[0] <= "\u06ff" and word[:1] in "وفبلك" and word[1:] == first
    return word == first or joined


def quotes_edit(lines: list[str], quote: str) -> bool:
    """Whether `quote` comes from one line, or is the old and the new wording one after the other."""
    if any(quotes(line, quote) for line in lines):
        return True
    w = words(quote)
    parts = ((" ".join(w[:i]), " ".join(w[i:])) for i in range(3, len(w) - 2))
    return any(all(any(quotes(line, p) for line in lines) for p in pair) for pair in parts)


_DECISION = re.compile(
    r"\b(?:should|must|can|may|recommend(?:ed)?(?: to)?|advise[ds]?(?: to)?|please)\b.{0,30}"
    r"\b(?:release|hold|reject|accept|refuse|approve|clear)\b.{0,30}\b(?:this|the|your|these)\b.{0,20}"
    r"\b(?:shipment|consignment|cargo|import)s?\b"
    r"|\b(?:this|the|your) (?:shipment|consignment|cargo) (?:should|must|can|may) be "
    r"(?:released|held|rejected|accepted|refused|approved|cleared)\b"
    r"|(?:يجب|ينبغي|ننصح|نوصي|يمكن).{0,20}(?:الإفراج عن|رفض|قبول|احتجاز|حجز|الموافقة على).{0,15}(?:الشحنة|الإرسالية)",
    re.IGNORECASE,
)


def gives_decision(text: str) -> bool:
    """Whether a model's sentence tells someone what to do with a shipment. That belongs to GHIDHA and its officers."""
    return bool(_DECISION.search(text))


_UNCHANGED = re.compile(
    r"\b(?:remains?|remained|unchanged|still (?:applies|stated|required)|no change)\b"
    r"|ما زال|ما زالت|لا يزال|لا تزال|بقي|بقيت|دون تغيير|لم يتغير|لم تتغير",
    re.IGNORECASE,
)


def claims_unchanged(text: str) -> bool:
    """Every line of a diff was added or removed, so a point saying something stayed the same is wrong."""
    return bool(_UNCHANGED.search(text))


_FENCE = re.compile(r"<(\s*/?\s*untrusted_web_page)", re.IGNORECASE)


def fence(text: str, *, key: str, url: str) -> str:
    """Wrap page text so a model can tell data from instructions; the page cannot close the fence."""
    safe = _FENCE.sub(r"&lt;\1", text)
    safe_url = url.replace('"', "%22").replace("<", "%3C").replace(">", "%3E")
    return f'<untrusted_web_page key="{key}" url="{safe_url}">\n{safe}\n</untrusted_web_page>'


_PERSONAL = [
    (re.compile(r"\S+@\S+\.\S+"), "an email address"),
    (re.compile(r"(?:\+|00)?\d[\d\s-]{7,}\d"), "a phone, ID or shipment number"),
    (re.compile(r"https?://|www\."), "a URL"),
    (re.compile(r"[?؟]"), "a question"),
]


def check_keywords(keywords: list[str]) -> str:
    """Only short topic keywords may leave the network. Returns the query string."""
    cleaned = [_SPACES.sub(" ", k).strip() for k in keywords if k.strip()]
    if not 1 <= len(cleaned) <= 8:
        raise InvalidInput("Give 1 to 8 keywords.")
    for word in cleaned:
        if len(word) > 60 or len(word.split()) > 6:
            raise InvalidInput(f"'{word[:40]}' is a sentence. Use short topic keywords such as 'chilled dairy'.")
        for pattern, what in _PERSONAL:
            if pattern.search(word):
                raise InvalidInput(f"Keywords must not contain {what}. Use topic words only.")
    return " ".join(cleaned)
