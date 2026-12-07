"""Search text normalization shared by index builds and queries."""
import re, unicodedata

# Letters that are not accented forms, so Unicode decomposition leaves them alone.
LETTERS = str.maketrans({"æ": "ae", "œ": "oe", "ø": "o", "ß": "ss", "đ": "d", "ð": "d", "þ": "th", "ł": "l", "ı": "i"})
WORD = re.compile(r"\w+")
SPACE_SEPARATED = re.compile(r"\S+")


def fold(text):
    text = unicodedata.normalize("NFKD", text.lower().translate(LETTERS))
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn").replace("&", " and ")


def words(text):
    return WORD.findall(fold(text))


def search_text(*parts):
    """Folded words, plus punctuation-free forms of words like AC/DC or Ke$ha."""
    folded = fold(" ".join(parts))
    extra = []
    for token in SPACE_SEPARATED.findall(folded):
        pieces = WORD.findall(token.replace("$", "s"))
        if len(pieces) > 1 or (pieces and "$" in token):
            extra.append("".join(pieces))
    return " ".join([folded, *extra])
