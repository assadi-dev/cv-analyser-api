"""
Brings the feminine of a French word back to its masculine, for comparison only.

A CV that says "Développeuse" covers an offer asking for a "Développeur".
Everything here works on lowercased words without accents.
"""

import re

# "developpeur·euse", "developpeur(se)", "consultant.e.s": the ending added for
# the other gender would otherwise count as a word of its own.
_INCLUSIVE_RE = re.compile(
    r"(?<=[a-z]{3})(?:[·•‧∙./-]|\()"
    r"(?:euse|trice|rice|ienne|iere|ere|se|ne|le|ve|e)\)?"
    r"(?:[·•‧∙.]s)?(?![a-z0-9-])"
)

_ENDINGS = (("trice", "teur"), ("euse", "eur"), ("eure", "eur"), ("iere", "ier"), ("ienne", "ien"))
# Below this, the ending is most of the word: "heure", "biere".
_MIN_STEM = 2

# The "-ante" and "-ale" words are listed: as a rule, "vente" would become "vent".
_PAIRS = {
    "consultante": "consultant",
    "assistante": "assistant",
    "gerante": "gerant",
    "commerciale": "commercial",
    "adjointe": "adjoint",
    "avocate": "avocat",
}

# The other word exists and means something else.
_NOT_A_FEMININE = frozenset({"carriere", "portiere", "motrice", "glaciere", "cafetiere", "chaudiere"})


def strip_inclusive_endings(text: str) -> str:
    return _INCLUSIVE_RE.sub("", text)


def masculine(word: str) -> str:
    """The masculine spelling of a word, or the word itself. A plural stays one."""
    singular = word.removesuffix("s")
    plural = word[len(singular):]
    if singular in _PAIRS:
        return _PAIRS[singular] + plural
    if singular in _NOT_A_FEMININE:
        return word
    for feminine, ending in _ENDINGS:
        if singular.endswith(feminine) and len(singular) - len(feminine) >= _MIN_STEM:
            return singular.removesuffix(feminine) + ending + plural
    return word
