# Style guide

What a reader meets on `/monitor`, `/design` and the weekly digest follows
these eight rules. They were decided in
[Batch 12, decision 1](implementation-plan.md#batch-12--the-reading-decisions).
`prose-auditor` grades the rendered pages against this file; the rules marked
**test** are also enforced in the gate.

Every example below is an invented book.

## The eight rules

### 1. Verdict first, then the number, then stop

Lead with what the reader should conclude. Give the figure that supports it.
Do not explain the figure unless it needs it.

> Before: "Hedge efficiency is 5.99x: the crash payoff in this -25% SPX
> scenario, as a multiple of a year's carry, acceptable."
> After: "Acceptable: the hedge pays 6.0x a year's carry in the IPS crash."

**Check: test.** A registered template whose blank is a status word with a
level places that blank within its first three words
(`tests/test_sentences.py`).

### 2. One sentence, one idea; aim for under 20 words

A "which", a "where" or a parenthesis is usually a second sentence, or a
footnote. Over 30 words is a failure in `prose-auditor`.

> Before: "Sized so the hedge's gross crash value covers the offset; convexity
> is net of premium, so an offset-sized ladder lands just under the band."
> After: "Sized to cover the offset. Convexity is net of premium, so the ladder
> lands just under the band."

**Check: test.** A registered template's longest rendering is 30 words or
fewer (`longest_rendering`). The renders of the four cold-read states are
ratcheted: a surface's count of sentences over 30 words may fall and may not
rise. `prose-auditor` flags over 20 as a WARN.

### 3. Say it once

A definition, window or caveat that applies to every row lives in the word
key or one footnote, never in each row.

> Before: "on prices 3 sessions old" on nineteen headings.
> After: one line at the head of the page, and the heading says only what it
> measures.

**Check: test.** A sentence of six words or more printed twice on one surface
fails, counted over the four cold-read states
(`tests/test_prose_standard.py`). It starts as a ratchet at the baseline,
which each layout PR lowers.

### 4. Round to the decision

Whole shares. "About 9 months", not 275 days. Compact money on a card
(`$1.2M`), full money in the detail. A percentage on a card is whole, except
under 10 (0.46 against a ceiling of 2 is "0.5%", not "0%") and next to the band
edge it is graded against: 9.96 against a floor of 10 never shows as 10.

**Check: the formatter.** A registered template's blank is rounded by its
kind and the context (`CARD` or `DETAIL`); a call site never picks places.
See the rounding table below.

### 5. Tables for parallel facts, prose for judgement

Three choices with costs make a three-row table. A single judgement is a
sentence.

**Check: `prose-auditor` only.**

### 6. Name things by what they mean, not how they are computed

The precise term is one hover away. A reader does not see an enum value, a
structure tag in brackets, or a function's own name.

> Before: "[spread-a] Do this" (a tag, and the member's `.value`)
> After: "Do this: the spread's long leg"

**Check: test.** `tests/test_typed_words.py` fails a status word typed
outside the registry. Print a member with `say(member)`, never `.value`.

### 7. Active voice, present tense, no double negatives

> Before: "One that cannot be measured does not fire."
> After: "An unmeasured trigger stays silent."

A status word that names an absence (GAP, LOSS UNCHECKED, INCOMPLETE, not
measured) is not a negative.

**Check: `prose-auditor` only.** A passive-voice count is not reliable
enough to gate on.

### 8. Let silence speak

A panel with nothing to say earns one line. An empty queue is one sentence;
a quiet week's email can stop there.

**Check: `prose-auditor`**, and the empty queue's one line is pinned in the
queue's tests.

## Rounding, by kind and context

| Kind | Card | Detail |
| --- | --- | --- |
| Money | compact (`$1.23M`) | full dollars (`$1,234,567`) |
| Percent | whole percent (a reading against a band edge keeps the places that stay off the edge, and one place under 10) | one place |
| Percentage points | whole | one place |
| Multiple | one place | two places |
| Span | "about 9 months" from 60 days, else days | days |
| Count, date | the same | the same |

The formatters are `deltadewa/formatters/values.py`'s. A span said as months
on a card is display rounding only: a roll window is calendar months before a
leg's own expiry (`clock.months_before`), never a 30-day month.

## Sentences are templates

`deltadewa/analysis/sentences.py` registers a sentence as a template with
typed blanks, so it can be checked without rendering a page:

```python
Sentence("queue.by", "By {date}.", {"date": DATE})
sentence("queue.by", context=Context.CARD, date=day)  # "By 10 Mar 2027."
```

A blank is one of: a status word (a member of a registry enum, printed by
`say`), money, a percentage, percentage points, a multiple, a date, a span,
a count or a phrase (with its most words declared). A new sentence is
registered by the PR that writes it. What is not registered yet is held to
the rules by the render checks above.

## One word for one thing

Decided in #658. The registry (`analysis/vocabulary.py`) holds the words.

| Say | Not |
| --- | --- |
| outside policy | outside its band |
| by 6 Dec 2026 (the date slot) | Due by, roll by |
| covering count | the count that covers the offset |
| weekly digest | weekly email |
| not measured (could not) | a dash; a dash is nothing to show |
| may be longer than shown | where the count may be short |
| Nothing needs you | any other spelling |
| accepted until 6 Dec 2026 | holds until |
| Decide now / Do now (an undated item) | Due now |
| now (the next roll, when a leg is at ROLL NOW or a lot has expired unsettled) | due now |
| Price of protection now | Protection to buy now (it reads as an instruction beside Market timing) |

## Glossary

`TERMS` in `analysis/vocabulary.py` is the only glossary. The pages' word key
and the digest footer both read it, and the footer glosses only what the
digest printed. A term's pattern matches the term and not the prose around
it; `tests/test_glossary.py` pins one phrase it must match and one it must
not.

## Standing rules

- No live book figure in anything tracked or public: no strike, expiry,
  quantity, premium, price, spot level, or a date derived from a live leg.
  Use an invented book, or describe a leg by class.
- A date or a figure a reader sees goes through
  `deltadewa/formatters/values.py`.
