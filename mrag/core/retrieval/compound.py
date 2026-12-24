"""The second reading of a Japanese question, for the `xhybrid` strategy.

`hybrid`'s keyword arm joins every content segment of the question with AND.
A long question in natural language then asks one chunk to hold all of its
words, and usually none does: the arm returns nothing and the search runs on
vectors alone. `xhybrid` reads such a question a second time, as its
compounds — the runs of kanji, katakana and Latin letters a technical term is
written in — each searched as a phrase and joined with OR. A search that does
not rerank then fetches that reading `REORDER_DEPTH` deep and reorders it by
how much of the question each chunk holds.

Everything here works on segments the index's own tokenizer produced, and has
no database access: `keyword.py` supplies the segments and the counts.
"""
from __future__ import annotations

import math
import unicodedata

# How many hits the second reading fetches before it is reordered.
REORDER_DEPTH = 50

# What a chunk earns for a run when it holds some of the run's segments but not
# the run itself, per share of the run's distinct segments it holds.
_PARTIAL = 0.7

# The u-row kana a Japanese verb's plain form ends in.
_U_ROW = "うくすつぬふむゆるぐずづぶぷ"


def _is_kanji(character: str) -> bool:
    code = ord(character)
    return (
        0x3005 <= code <= 0x3007
        or 0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x323AF
    )


def _is_hiragana(character: str) -> bool:
    return 0x3041 <= ord(character) <= 0x309F


def _is_compound_character(character: str) -> bool:
    """A kanji, a katakana (the long-vowel mark included, the middle dot not),
    an ASCII Latin letter or a Greek letter. Greek is there for units: NFKC
    turns the micro and ohm signs into Greek letters."""
    code = ord(character)
    return (
        _is_kanji(character)
        or 0x30A1 <= code <= 0x30FA
        or 0x30FC <= code <= 0x30FF
        or 0x0391 <= code <= 0x03A9
        or 0x03B1 <= code <= 0x03C9
        or ("a" <= character <= "z")
        or ("A" <= character <= "Z")
    )


def _is_compound_segment(segment: str, stop: frozenset[str]) -> bool:
    """Whether a segment can be part of a compound. Digits and symbols end
    one, and so does a stop segment written in kanji: `何` in `最低何kPa以上`
    shapes the question and is never in the passage that answers it."""
    return bool(segment) and all(map(_is_compound_character, segment)) and segment not in stop


def _is_mixed_segment(segment: str) -> bool:
    """Hiragana mixed with compound characters and nothing else: `締付け`,
    `粉じん`, but also the verb `測る`."""
    kana = letters = False
    for character in segment:
        if _is_hiragana(character):
            kana = True
        elif _is_compound_character(character):
            letters = True
        else:
            return False
    return kana and letters


def _joins_compound(
    segments: list[str], index: int, current: list[str], stop: frozenset[str]
) -> bool:
    """Whether the segment at `index` of one piece joins the run `current`.

    A compound segment always does. Two shapes with hiragana in them do too,
    because technical words carry it:

    - a mixed segment that is not a stop segment, does not end in a u-row kana
      and is followed by a compound or mixed segment: `締付け / トルク` is a
      run, while `測る / 油温` (a verb) is not;
    - `さ` right after a one-kanji segment of the run: `厚 / さ`.
    """
    segment = segments[index]
    if _is_compound_segment(segment, stop):
        return True
    if (
        _is_mixed_segment(segment)
        and segment not in stop
        and segment[-1] not in _U_ROW
        and index + 1 < len(segments)
        and (
            _is_compound_segment(segments[index + 1], stop)
            or _is_mixed_segment(segments[index + 1])
        )
    ):
        return True
    return (
        segment == "さ"
        and bool(current)
        and len(current[-1]) == 1
        and _is_kanji(current[-1])
    )


def compound_runs(pieces: list[list[str]], stop: frozenset[str]) -> list[list[str]]:
    """The question's compounds, in its order: every longest run of segments
    that join (`_joins_compound`), two characters or more in all.

    `pieces` is the question split at its whitespace, each piece segmented on
    its own, and a run never crosses from one piece into the next: words a
    reader typed apart are searched apart.
    """
    runs: list[list[str]] = []
    for piece in pieces:
        current: list[str] = []
        for index in range(len(piece)):
            if _joins_compound(piece, index, current, stop):
                current.append(piece[index])
            elif current:
                runs.append(current)
                current = []
        if current:
            runs.append(current)
    return [run for run in runs if sum(map(len, run)) >= 2]


def term_phrase(term: list[str]) -> str:
    """The FTS5 phrase for a term: its segments quoted and adjacent. A quote
    inside a segment is made a space, so no segment can end the literal."""
    return "(" + " + ".join('"' + segment.replace('"', " ") + '"' for segment in term) + ")"


def compound_phrase_expression(pieces: list[list[str]], stop: frozenset[str]) -> str | None:
    """The FTS5 expression of the second reading: each compound a phrase,
    joined with OR. None when the question holds no compound, which the caller
    answers with zero hits.

    A phrase of adjacent segments matches `空気圧` and not `空気の圧力`, and
    only in a chunk the index cut into the same segments.
    """
    phrases = [term_phrase(run) for run in compound_runs(pieces, stop)]
    return " OR ".join(phrases) if phrases else None


def segmentable_text(text: str) -> str:
    """The text a chunk or a question is segmented from: NFKC, quotes made
    spaces, and runs of whitespace made one space."""
    return " ".join(unicodedata.normalize("NFKC", text).replace('"', " ").split())


def document_name(filename: str | None) -> str:
    """The name a document's chunks are scored under when the second reading
    is reordered: the filename before its last dot, NFKC normalized, or the
    empty string.

    A file added on macOS keeps its name decomposed, and the question's
    compounds are normalized, so the name as stored would match on one system
    and not on another.
    """
    return unicodedata.normalize("NFKC", (filename or "").rsplit(".", 1)[0]).strip()


def holds_term(tokens: list[str], term: list[str]) -> bool:
    """Whether `tokens` hold `term`'s segments side by side, in order."""
    return any(tokens[at : at + len(term)] == term for at in range(len(tokens) - len(term) + 1))


def query_terms(
    runs: list[list[str]], segments: list[str], stop: frozenset[str]
) -> tuple[list[list[str]], list[str]]:
    """What a chunk is scored by: the question's distinct runs, and its
    distinct content segments that no run holds, in the question's order.

    `segments` is the whole question segmented at once. Function words are
    dropped, and so is a segment with no letter or digit (`?`, `、`): the
    tokenizer keeps punctuation as segments, and a question mark would weigh
    as a rare word.
    """
    distinct: list[list[str]] = []
    for run in runs:
        if run not in distinct:
            distinct.append(run)
    inside = {segment for run in distinct for segment in run}
    others: list[str] = []
    for segment in segments:
        if (
            segment not in stop
            and any(character.isalnum() for character in segment)
            and segment not in inside
            and segment not in others
        ):
            others.append(segment)
    return distinct, others


def term_weight(total: int, held: int) -> float:
    """A term's BM25 idf: `ln(1 + (N - n + 0.5) / (n + 0.5))` for `held` of
    `total` chunks holding it."""
    return math.log(1.0 + (max(total - held, 0) + 0.5) / (held + 0.5))


def _chunk_value(
    runs: list[list[str]],
    terms: list[list[str]],
    weights: list[float],
    tokens: list[str],
    raw: str,
) -> float:
    """Coverage by rarity plus exactness, each in [0, 1].

    Coverage: each term counts by its weight; a chunk holding the term whole
    earns all of it, one holding only some segments of a run earns `_PARTIAL`
    of the share it holds. Exactness: the share of the runs whose letters
    stand in the chunk's text side by side, as the question wrote them.
    """
    positions: dict[str, list[int]] = {}
    for at, token in enumerate(tokens):
        positions.setdefault(token, []).append(at)
    shares: list[float] = []
    for term in terms:
        whole = any(tokens[at : at + len(term)] == term for at in positions.get(term[0], ()))
        if whole:
            shares.append(1.0)
        elif len(term) > 1:
            distinct = list(dict.fromkeys(term))
            held = sum(segment in positions for segment in distinct)
            shares.append(_PARTIAL * held / len(distinct))
        else:
            shares.append(0.0)
    total = sum(weights)
    coverage = (
        sum(weight * share for weight, share in zip(weights, shares)) / total if total else 0.0
    )
    exact = sum("".join(run) in raw for run in runs) / len(runs) if runs else 0.0
    return coverage + exact


def reorder_order(
    runs: list[list[str]],
    others: list[str],
    weights: list[float],
    tokens: list[list[str]],
    raws: list[str],
    keep: int,
) -> list[int]:
    """The positions of the hits to keep, best first.

    `weights` holds one weight per term, the runs first and then the other
    segments; `tokens` and `raws` hold each hit's segments and its text, in the
    order the hits came. Equal values keep that order, which is BM25's.
    """
    terms = runs + [[segment] for segment in others]
    if len(weights) != len(terms) or len(tokens) != len(raws):
        raise ValueError("one weight per term and one token list per hit")
    values = [
        _chunk_value(runs, terms, weights, hit_tokens, raw)
        for hit_tokens, raw in zip(tokens, raws)
    ]
    order = sorted(range(len(raws)), key=lambda index: -values[index])
    return order[:keep]


__all__ = [
    "REORDER_DEPTH",
    "compound_phrase_expression",
    "compound_runs",
    "query_terms",
    "document_name",
    "holds_term",
    "reorder_order",
    "segmentable_text",
    "term_phrase",
    "term_weight",
]
