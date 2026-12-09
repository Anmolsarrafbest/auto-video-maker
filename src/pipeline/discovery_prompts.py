"""Load versioned discovery instructions and validate the spoken script."""

import json
import re

from src.core.paths import ROOT
from src.pipeline.discovery_numbers import article_numbers, key_numbers

PROMPT_VERSION = "v2"
BANNED_WORDS = re.compile(
    r"\b(?:essentially|brilliant|fascinating|incredible|amazing|collective|structural|mere|testament|example\s+of\s+how)\b",
    re.I,
)


def discovery_prompt(stage, context, **options):
    template = (ROOT / "prompts" / f"{stage}_{PROMPT_VERSION}.md").read_text(encoding="utf-8")
    return template.rstrip().format(context=json.dumps(context, ensure_ascii=False), **options)


def normalize_text(text):
    return " ".join(text.translate(str.maketrans("‘’“”", "''\"\"")).split())


def spoken_word_count(text):
    return len(re.findall(r"\w+(?:['’]\w+)*", text))


def script_violations(draft, source_text, accepted_low, accepted_high, banned_openers, *, enforce_length=True):
    hook = normalize_text(draft["hook"])
    explanation = normalize_text(draft["explanation"])
    spoken = f"{hook} {explanation}"
    count = spoken_word_count(spoken)
    problems = []
    if enforce_length and not accepted_low <= count <= accepted_high:
        problems.append(f"Narration has {count} words (expected {accepted_low}–{accepted_high}).")
    if banned_openers.search(hook) or "?" in hook or not 1 <= spoken_word_count(hook) <= 15:
        problems.append("Use a declarative hook of at most 15 words with an original opening.")
    if BANNED_WORDS.search(spoken):
        problems.append("Narration contains banned wording.")
    sentences = [sentence for line in (hook, explanation)
                 for sentence in re.split(r'(?<=[.!?])[\"\']?\s+', line) if sentence]
    if enforce_length and any(spoken_word_count(sentence) > 15 for sentence in sentences):
        problems.append("Every sentence must have at most 15 spoken words.")
    excerpt = normalize_text(draft["evidence_excerpt"])
    if not excerpt or len(excerpt) > 700 or excerpt not in normalize_text(source_text):
        problems.append("The evidence excerpt must be a non-empty exact passage from the source text.")
    if missing := key_numbers(spoken) - article_numbers(source_text):
        problems.append("Numbers missing from the source: " + ", ".join(map(str, sorted(missing))) + ".")
    claim = normalize_text(draft["core_claim"])
    if not claim or len(claim) > 350 or claim.rstrip('\"\'') not in {
            sentence.rstrip('\"\'') for sentence in sentences}:
        problems.append("The core claim must be a full sentence copied from the narration.")
    return problems
