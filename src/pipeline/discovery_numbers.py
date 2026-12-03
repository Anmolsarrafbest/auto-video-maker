"""Compare numbers in English narration and visual callouts with article text."""

from decimal import Decimal
import re


SMALL = {word: value for value, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
    "sixteen seventeen eighteen nineteen".split())}
TENS = {word: value * 10 for value, word in enumerate(
    "twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
SCALES = {"hundred": 100, "thousand": 1000, "million": 10**6, "billion": 10**9, "trillion": 10**12}
ORDINALS = dict(zip(
    "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth "
    "fifteenth sixteenth seventeenth eighteenth nineteenth".split(), list(SMALL)[1:]))
ORDINALS.update({word[:-1] + "ieth": word for word in TENS})
ORDINALS.update({word + "th": word for word in SCALES})
NUMBER_WORDS = SMALL | TENS | SCALES | ORDINALS
VALUES = SMALL | TENS | SCALES
TOKEN = re.compile(r"(?<!\w)[+-]?\d+(?:,\d{3})*(?:\.\d+)?(?:st|nd|rd|th)?\b|[a-z]+", re.I)
MEASUREMENT = re.compile(r"([\w.,+-]+)\s*(?:%|°[CF]\b|(?:millimet(?:er|re)s?|centimet(?:er|re)s?|"
                         r"met(?:er|re)s?|kilomet(?:er|re)s?|miles?|grams?|kilograms?|lit(?:er|re)s?|"
                         r"seconds?|minutes?|hours?|percent|degrees?|km|cm|mm|kg|mph)\b)", re.I)


def key_numbers(text):
    """Ignore informal small counts but keep measurable quantities and specific counts."""
    without_ordinals = re.sub(r"\b(?:first|second|third)\b", " ", text, flags=re.I)
    return ({number for number in article_numbers(without_ordinals) if abs(number) >= 3}
            | {number for match in MEASUREMENT.finditer(text) for number in article_numbers(match[1])})


def article_numbers(text):
    """Support digits, English cardinal/ordinal forms, decimals and spoken years."""
    tokens = list(TOKEN.finditer(text.lower()))
    numbers = set()
    cursor = 0
    while cursor < len(tokens):
        word = tokens[cursor].group()
        canonical = ORDINALS.get(word, word)
        if word not in NUMBER_WORDS and not re.match(r"[+-]?\d", word):
            cursor += 1
            continue
        cursor += 1
        if canonical in VALUES:
            initial = VALUES[canonical]
        else:
            initial = Decimal(re.sub(r"(?:st|nd|rd|th)$", "", word).replace(",", ""))
        whole = Decimal(initial)
        previous = canonical
        subtotal = Decimal(0)
        while cursor < len(tokens) and re.fullmatch(r"[\s-]+", text[tokens[cursor - 1].end():tokens[cursor].start()]):
            term = tokens[cursor].group()
            term = ORDINALS.get(term, term)
            following = tokens[cursor + 1].group() if cursor + 1 < len(tokens) else ""
            if term == "point" and following in SMALL and SMALL[following] < 10:
                cursor += 1
                fraction = ""
                while (cursor < len(tokens) and tokens[cursor].group() in SMALL and SMALL[tokens[cursor].group()] < 10
                       and text[tokens[cursor - 1].end():tokens[cursor].start()].isspace()):
                    fraction += str(SMALL[tokens[cursor].group()])
                    cursor += 1
                if fraction:
                    whole += Decimal("0." + fraction) * (-1 if whole < 0 else 1)
                    previous = "fraction"
                    continue
                break
            if term == "oh" and previous in SMALL and 10 <= SMALL[previous] <= 20 and following in SMALL:
                whole = whole * 100 + SMALL[following]
                cursor += 2
                break
            if term == "and" and previous in SCALES and following in NUMBER_WORDS:
                cursor += 1
                continue
            if term in SCALES:
                whole = (whole or 1) * SCALES[term]
                if term != "hundred":
                    subtotal += whole
                    whole = Decimal(0)
            elif term in SMALL or term in TENS:
                value = VALUES[term]
                if previous in SMALL and 10 <= SMALL[previous] <= 20 and (term in TENS or value >= 10):
                    whole = whole * 100 + value
                elif previous in SCALES or (previous in TENS and value < 10):
                    whole += value
                else:
                    break
            else:
                break
            previous = term
            cursor += 1
        numbers.add(subtotal + whole)
    return numbers
