"""
Decoding of the covert "pizza order" codes.

When a user cannot speak freely they "order a pizza". Certain order details
carry a hidden meaning that goes into the alert sent to their contacts:

    spicy / extra spicy / hot   -> the attacker may be armed
    extra napkins               -> someone is injured
    extra cheese                -> the threat is in the room with them
"""

import re
from typing import Dict, List

CODES = [
    ("armed", re.compile(r"\b(?:extra\s+)?(?:spicy|spicier|hot\s+(?:one|sauce|and\s+spicy))\b", re.I),
     "attacker may be armed"),
    ("injured", re.compile(r"\b(?:extra|more|lots\s+of)\s+napkins?\b", re.I),
     "someone is injured"),
    ("present", re.compile(r"\bextra\s+cheese\b", re.I),
     "the threat is in the room with them"),
]

ORDER_WORDS = re.compile(r"\b(?:pizza|order|delivery|deliver|pepperoni|margherita|toppings?|napkins?)\b", re.I)

NEGATED = re.compile(r"\b(?:no|not|without|don't|dont|never)\s+(?:\w+\s+){0,2}$", re.I)


def looks_like_order(text: str) -> bool:
    return bool(ORDER_WORDS.search(text))


def decode_order(text: str) -> List[Dict[str, str]]:
    """Return the codes found in one message, skipping negated ones
    ("no spicy", "without extra cheese")."""
    found = []
    for name, pattern, meaning in CODES:
        for m in pattern.finditer(text):
            if NEGATED.search(text[:m.start()]):
                continue
            found.append({"code": name, "phrase": m.group(0), "meaning": meaning})
            break
    return found


def summary(codes: List[Dict[str, str]]) -> str:
    return "; ".join(sorted({c["meaning"] for c in codes}))
