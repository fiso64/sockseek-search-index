"""Search text normalization for the index builds. Sockseek splits what is typed the same way
(Sockseek.Server/SearchCompletions/SearchCompletionText.cs): change both together."""
import re, unicodedata

# Letters that are not accented forms, so Unicode decomposition leaves them alone.
# Python lower-cases a final Σ to ς, Sockseek to σ: both fold it to σ.
LETTERS = str.maketrans({"æ": "ae", "œ": "oe", "ø": "o", "ß": "ss", "đ": "d", "ð": "d", "þ": "th", "ł": "l", "ı": "i", "ς": "σ"})
# The index splits names at underscores, which \w has.
WORD = re.compile(r"[^\W_]+")
SPACE_SEPARATED = re.compile(r"\S+")
# Symbols standing in for letters, as in Ke$ha, P!nk or $uicideboy$: $ beside a letter, ! between letters.
DOLLAR = re.compile(r"(?<=[^\W\d_])\$|\$(?=[^\W\d_])")
BANG = re.compile(r"(?<=[^\W\d_])!(?=[^\W\d_])")
ROMAN = re.compile(r"x{0,3}(?:ix|iv|v?i{0,3})")
ROMAN_VALUES = {"i": 1, "v": 5, "x": 10}
# Punctuation that can be a name, as in !!! or ?, unlike dashes, quotes and brackets. Symbols (+, ÷, ★) can too.
NAMING_PUNCTUATION = "!?#%*@"
# Brackets and quotes around a name are not part of it: (!!!) is !!!.
ENCLOSING = {"Ps", "Pe", "Pi", "Pf"}


def fold(text):
    # Lower case and spell out letters after decomposing: ™ decomposes to TM, ǣ to æ.
    text = unicodedata.normalize("NFKD", text.lower()).lower().translate(LETTERS)
    return "".join(ch for ch in text if unicodedata.category(ch) != "Mn").replace("&", " and ")


def number(word):
    """A number's plain spelling, when the word spells one otherwise: 04 as 4, a roman numeral from II to XXXIX as digits."""
    if re.fullmatch(r"0[0-9]+", word):
        return word.lstrip("0") or "0"
    if len(word) >= 2 and ROMAN.fullmatch(word):
        values = [ROMAN_VALUES[letter] for letter in word]
        return str(sum(-value if value < following else value for value, following in zip(values, values[1:] + [0])))
    return None


def spellings(token):
    """The other spellings a space-separated folded word is indexed by, beside its words: without punctuation and
    with symbols as letters (AC/DC as acdc, P!nk as pink), numbers by value (04 and IV as 4), and a name of symbols
    alone, such as !!!, as one word."""
    words = WORD.findall(token)
    found = []
    joined = "".join(WORD.findall(BANG.sub("i", DOLLAR.sub("s", token))))
    if joined and (len(words) > 1 or joined != "".join(words)):
        found.append(joined)
    found += [plain for word in words if (plain := number(word))]
    if not words and any(ch in NAMING_PUNCTUATION or unicodedata.category(ch).startswith("S") for ch in token):
        found.append("sym" + "".join(f"{ord(ch):x}" for ch in token if unicodedata.category(ch) not in ENCLOSING and ch not in "'\""))
    return [spelling for spelling in dict.fromkeys(found) if spelling not in words]


def search_text(*parts):
    """The text indexed for a name: its folded words and their other spellings."""
    folded = fold(" ".join(parts))
    return " ".join([folded, *(spelling for token in SPACE_SEPARATED.findall(folded) for spelling in spellings(token))])
