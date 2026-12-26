# The quarterly review

About 30 minutes, once a quarter. You need the dashboard address, the latest
Monday email (the **digest**) and this page. You do not need a terminal unless
step 2 sends you there.

The review ends with one button, **Confirm review**. Until you press it,
nothing in this checklist changes anything.

**Three words, used everywhere:**

- **Do this**: something needs a decision or an action, by its date where one
  is shown.
- **Worth a look**: something changed or is coming due. It can wait.
- **Nothing needs you**: nothing is asking. A breach you have accepted can
  still be listed here, quietly: it is still outside its limit.

## The steps

### 1. Read last Monday's email subject (2 min)

It says **DO THIS**, **WORTH A LOOK** or **NOTHING NEEDS YOU**. If **PRICING
FEED DOWN** comes first, the prices behind it are old.

### 2. Open the Monitor page and check the prices (2 min)

Open `/monitor#action-queue` (the dashboard address, then this). The line at
the top of the page says which day's closing prices everything is worked out
on.

- If a line there begins **Override active:**, a typed figure is standing in
  for the market's. Step 7 asks about it.
- If it says **PRICING FEED DOWN**, tell the operator: mending it is their
  job. If it cannot be mended now, carry on and write down that the figures
  were old. (The operator: RUNBOOK
  [§12](RUNBOOK.md#12-verifying-the-last-run-succeeded) shows how to check
  whether the last refresh ran, [§11](RUNBOOK.md#11-running-each-job-manually)
  runs it again, then `docker compose restart app`.)

### 3. Read "Does anything need doing?" (4 min)

On `/monitor#action-queue`. The first line counts what is below it. Note each
**Do this** item, and its date: **By** a date, or **Do now** (**Decide now** for a decision). Each says
why, and what doing it looks like. A breach is a small table: the reading now, the
limit, and whether it needs more hedge or less. **Standing since** a date,
**(3rd week)**, means it has now been there three weeks running; **new since
the last weekly email** means it began after the latest Monday email, and
**new this week** that the latest Monday email already showed it. An item
with several readings says either that **both** (or **all**) have stood since a date, or,
when they differ, that **the oldest**, naming it, has; each row then gives its
own week.

Then read **Worth a look**: a roll with a date can be there. If an item says
the review record cannot be read, tell the operator: until it is mended, no
earlier decision counts.

### 4. Read "Where the program stands" (3 min)

On `/monitor#section-standing`. The line under the heading counts the five
cards inside their bands and names any outside or not measured. Each card
shows a figure, a verdict (**PASS** or **FAIL** for the four limits) and its
band. **Not measured** (a figure could not be worked out) is an answer too:
write down why the card's hover gives. A breach you accepted earlier still
reads **FAIL**, with the date you accepted it beside it. What the program has
cost so far is under **Positions and rolls**, in its cost block. **Not yet
measurable** (the cost, before two marks) and **Not checked yet** (the cost
against the budget, on a record shorter than a year) are answers there too.

For anything outside a limit, note since when: its queue item says so.

### 5. For each roll item, read the roll plan (7 min)

A **roll** replaces an option before it loses its value as protection. On a
roll item, **Open on /design** goes to the **Roll plan**
(`/design#section-roll-plan`), which gives the replacement strike and what
rolling costs. In its Action column, **ROLL NOW** and **ROLL BY** ask for a
roll. **ROLL IF ADDING** asks for nothing on its own: the book is short of
protection overall, so roll that option only if you decide to add protection,
which is the one decision on its breach item. **DELAY** means one is
warranted but not worth making yet. A queue item headed **Review** and an
option's name is a check the program could not make. Note either.
The plan shows a strike and cost for a spread even when no row asks.

Decide, or note the date by which you will. The review does not record a roll:
after the trade, the operator records it ([RUNBOOK
§6.1](RUNBOOK.md#61-how-to-record-a-roll-a-close-and-an-expiry-446)), and
until then the item stays.

### 6. For each "Decision needed" item, read your choices (4 min)

A limit has been broken for long enough, or two limits pull opposite ways, so
the program asks what you want to do about it. The item lists **Your choices**
with what each costs, and says what happens if you choose none:

- **Act**: change the hedge. The item says which way.
- **Restructure the hedge** (offered when limits pull opposite ways): not
  costed here; the **Ladder composer** on the Design page prices a structure
  against the same limits. Record it in the form as **Act**.
- **Amend**: change the limit itself in the policy file (`ips.yaml`), with a
  written reason. This needs the operator, or someone who can deploy. It stays
  under **Do this** until the new limit is live, and asks again if the figure
  is outside that too.
- **Accept**: record that you live with it until the next review is
  overdue.

Choose **Decide later** if you cannot yet: the item stays.

### 7. Fill in the Quarterly review (6 min)

On the Design page, open **Quarterly review**, under the queue
(`/design#section-quarterly-review`). It has three parts.

1. **Dividend yield.** Compare the figure shown with the S&P 500 dividend
   yield that S&P Dow Jones Indices publishes (spglobal.com/spdji: the
   S&P 500 index page and its factsheet). Leave it, or type the new one. The
   program cannot show you the published figure. If you cannot find it, ask
   the operator before you confirm: confirming records yours as confirmed.
2. **Active overrides.** An override is a price someone typed in place of the
   market's, for when the market feed's figure was known to be wrong. It says
   why it was set. Keep it only if that reason still holds; if you do not
   know, clear it. Clearing
   it prices the book on the feed again. A kept one is raised again after
   `review.override_max_age_days`.
3. **Breaches.** The form lists those that belong to an item asking for a
   decision, and those that follow one you recorded. For each, choose, then write your
   **reason** and, under **Revisit if**, what would make you look again. Both
   are written down for the next reader; the program does not watch for them.
   For **Act**, give the date by which you will have made the change, as
   YYYY-MM-DD: if you mean to do it at a roll, the next roll's date the form
   shows, or your own date if it says no roll is scheduled. A decision that
   still holds is offered as **Keep**, which renews it; **Leave it, not
   renewed** keeps it until its date, then it lapses. One that has lapsed is
   chosen afresh, reason and all.

Press **Review** and read what will be recorded. The **Confirm review** button
appears only then.

### 8. Confirm once (2 min)

Press **Confirm review**. In the queue on the same page, an accepted breach
becomes a quiet line, one you will **Act** on or **Amend** is its own item,
and one you put off still asks. Anything the review does not cover, such as a
roll or a hedge trigger, stays as it was. Confirming records a review even if
you put every breach off: the next one is counted from today, and the yield is
recorded as confirmed.

## What happens after

- An **accepted** breach is listed quietly. The form shows the date it is
  accepted until: the day the next review turns overdue. It asks again if
  that day passes with no review, and sooner if the limit is changed, the
  figure breaks the other edge, or it gets materially worse. The program
  checks the last two once a week, with the Monday email.
- An **act** decision stays under **Do this** with your date. It asks again
  once that date passes, or sooner if its hold date passes with no review.
- The next review falls due after `review.interval_days`, and turns **Do
  this** after `review.grace_days` more.

This review is about the hedge. The operator's separate quarterly check that a
lost server could be rebuilt is [RUNBOOK
§14](RUNBOOK.md#14-quarterly-review--keeping-recovery-possible).
