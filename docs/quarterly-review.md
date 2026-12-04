# The quarterly review

About 30 minutes, once a quarter. You need the dashboard address, the latest
Monday email (the **digest**) and this page. You do not need a terminal unless
step 2 sends you there.

The review ends with one button, **Confirm review**. Until you press it,
nothing in this checklist changes anything.

**Three words, used everywhere:**

- **Do this**: something needs a decision or an action, by its date where one
  is shown.
- **Worth a look**: something changed or is coming due. No action required yet.
- **Nothing needs you**: nothing is asking. A breach you have accepted can
  still be listed here, quietly: it is still outside its limit.

## The steps

### 1. Read last Monday's email subject (2 min)

It says **DO THIS**, **WORTH A LOOK** or **NOTHING NEEDS YOU**. If
**PRICING FEED DOWN** comes first, the prices behind it are old.

### 2. Open the Monitor page and check the prices (2 min)

Open `/monitor#action-queue` (the dashboard address, then this). The line at the top of the page says
which day's closing prices everything is worked out on.

If it says **PRICING FEED DOWN**, stop and fix that first, or ask the
operator to: RUNBOOK [§12](RUNBOOK.md#12-verifying-the-last-run-succeeded)
says why the last refresh failed, and
[§11](RUNBOOK.md#11-running-each-job-manually) runs it again, after which the
app is restarted. If you cannot, finish the review and write down that the
figures were old.

### 3. Read "Does anything need doing?" (4 min)

On `/monitor#action-queue`. Note each **Do this** item and its
date. Each says why, and what doing it looks like.

### 4. Read "Where the program stands" (3 min)

On `/monitor#section-compliance`. The sentence says whether the
book is inside its written limits: **PASS**, **FAIL** or **INCOMPLETE** (a
figure could not be worked out). Under it are five numbers, including what the
program has cost so far.

For anything outside a limit, note since when: its queue item says so.

### 5. For each roll item, read the roll plan (7 min)

A **roll** replaces an option before it loses its value as protection. Each
roll item links to **Roll plan** on the Design page
(`/design#section-roll-plan`), which gives the replacement strike and what rolling costs. Decide, or note the
date by which you will.

### 6. For each "Decision needed" item, read the three choices (4 min)

A limit has been broken for long enough that the program asks what you want to
do about it:

- **Act**: change the hedge. The item says which way.
- **Amend**: change the limit itself in the policy file (`ips.yaml`), with a
  written reason. This needs the operator, or someone who can deploy.
- **Accept**: record that you live with it until the next review.

Choose **Decide later** if you cannot yet: the item stays.

### 7. Fill in the Quarterly review (6 min)

On the Design page, open **Quarterly review**, under the queue
(`/design#section-quarterly-review`). It has three parts.

1. **Dividend yield.** Compare the figure shown with S&P Dow Jones Indices'
   published S&P 500 dividend yield. Leave it, or type the new one.
2. **Active overrides.** An override is a price someone typed in place of the
   market's, for when the market feed's figure was known to be wrong. Keep it
   only if you know it is still wrong; if you do not know, clear it.
3. **Breaches.** For each, choose, and write your reason and what would make
   you look again. For **Act**, give the date you will act by, as YYYY-MM-DD.
   A decision recorded before is offered as **Keep**; keeping it renews it.

Press **Review** and read what will be recorded. The **Confirm review**
button appears only then.

### 8. Confirm once (2 min)

Press **Confirm review**. The queue on the same page should now show only what
you chose to keep or put off.

## What happens after

- An **accepted** breach is listed quietly until the next review. It asks
  again sooner if the review date passes, the limit is changed, the figure
  breaks the other edge, or it gets materially worse. The program checks the
  last two once a week, with the Monday email.
- An **act** decision stays under **Do this** with your date. Past the date it
  asks again.
- The next review falls due after `review.interval_days`, and turns **Do
  this** after `review.grace_days` more.

This review is about the hedge. The operator's separate quarterly check that a
lost server could be rebuilt is [RUNBOOK §14](RUNBOOK.md#14-quarterly-review--keeping-recovery-possible).
