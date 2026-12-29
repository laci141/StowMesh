# Issue without a document and loans

**Issue**: goods leave the warehouse without an ERP document (damaged, own use, a project). The lines are collected
on the reader — place, item, count — and issued in one step with the reason; all lines or none. Lines collected and
not issued are only on the reader, so leaving asks first.

**Loans**: a tool or a device is lent to a person (scanned card or a new ident with a name) and comes back later —
whole, damaged (into quarantine) or lost (issued with a reason).

## Issue

Code: [`app/lib/screens/issue.dart`](../../app/lib/screens/issue.dart) — `_scanPlace`, `_itemFirst`, `_scanItem`, `_add`,
`_issue`, `_send`, `_leave`, `retry`.

<!-- code: app/lib/screens/issue.dart IssueStage -->
```mermaid
stateDiagram-v2
    [*] --> place
    place --> item : scan the place
    place --> qty : scan a tag, its item is known
    place --> qty : scan the item, it lies free in one place
    place --> qty : scan the item free in more places, tap one (iss.where.#42;)
    item --> qty : scan the item
    item --> place : another place (iss.other_place)
    qty --> place : another place
    qty --> item : ADD (iss.add), the next item from the same place
    qty --> place : ADD after a tag
    item --> item : reason or project chosen (iss.reason.#42;, iss.project), a line removed (iss.remove.#42;)

    state "Issue N lines? Reason (iss.send_q)" as ask_send
    item --> ask_send : ISSUE (iss.send)
    place --> ask_send : ISSUE
    ask_send --> place : yes, issued, the lines are cleared
    ask_send --> item : no

    state "One step takes at most 100 lines (lines.full_q)" as ask_full
    qty --> ask_full : ADD with 100 lines already
    ask_full --> item : issue these now; the line in progress starts the next list
    ask_full --> qty : wait, the line is not added

    state "SKU: N typed, not added. Add it? (lines.unfinished_q)" as ask_unfinished
    qty --> ask_unfinished : scan another item with a count typed
    ask_unfinished --> qty : add N, the next item is set
    ask_unfinished --> qty : drop it, the next item is set
    ask_unfinished --> qty : ESC, the started line stays

    state "Discard N lines and leave? (iss.leave_q)" as ask_leave
    place --> scr_home : Back, no lines
    item --> ask_leave : Back or system Back with lines
    place --> ask_leave : Back with lines
    ask_leave --> scr_home : discard
    ask_leave --> item : stay
```

## Loans

Code: [`app/lib/screens/loans.dart`](../../app/lib/screens/loans.dart) — `LoansScreen._scan`, `_lend`, `_return`,
`LendScreen._scanBorrower`, `_askName`, `_scanPlace`, `_scanItem`, `_confirm`, `LoanReturnScreen._scanPlace`,
`_chooseLost`, `_lose`.

<!-- code: app/lib/screens/loans.dart -->
```mermaid
stateDiagram-v2
    [*] --> scr_loans : Loans
    scr_loans --> scr_lend : Lend (loan.lend), or scan a person's card
    scr_loans --> scr_return : tap a loan (loan.#42;), or scan its item or place
    scr_return --> scr_loans : returned or lost
    scr_lend --> scr_loans : Done
```

<!-- code: app/lib/screens/loans.dart LendStage -->
```mermaid
stateDiagram-v2
    [*] --> borrower : Lend
    [*] --> place : a person's card scanned in the list
    borrower --> place : scan a known card
    borrower --> scr_name : a new ident
    scr_name --> place : the name, Continue (loan.continue)
    scr_name --> borrower : cancel
    place --> item : scan the place
    place --> qty : scan a tag
    item --> qty : scan the item
    item --> place : another place (loan.other_place)
    qty --> place : another place
    qty --> qty : the return date (loan.due)
    qty --> item : LEND N (loan.confirm), the next item
    qty --> place : LEND N after a tag
    item --> scr_loans : Done (loan.done)
    place --> scr_loans : Done
```

<!-- code: app/lib/screens/loans.dart -->
```mermaid
stateDiagram-v2
    [*] --> scr_return : a loan tapped or scanned
    scr_return --> scr_return : whole, damaged or lost (loan.cond.#42;), the reason of the loss (loan.reason.#42;)
    scr_return --> scr_loans : scan the place it goes back to (damaged into quarantine)
    state "Held back by an older step: return N once more?" as ask_again
    scr_return --> ask_again : scan the place after a return held back
    ask_again --> scr_loans : yes
    ask_again --> scr_return : no
    state "Lost N, issue with the reason? (loan.lose_q)" as ask_lose
    scr_return --> ask_lose : LOST (loan.lose)
    ask_lose --> scr_loans : yes
    ask_lose --> scr_return : no
```
