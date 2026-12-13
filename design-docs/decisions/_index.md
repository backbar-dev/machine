---
title: Decision records
summary: The platform decisions that shaped Machine and its neighbours, each with its date, its alternatives and its reason, and how a record is kept when a decision changes.
weight: 90
lastmod: 2026-12-09
---

A decision record keeps one platform decision, so that nobody has to
reconstruct why the platform is the way it is. Each record is a page in this
folder, named for the decision. The records cover decisions that apply to every
instance. A choice that concerns one instance belongs in that instance's own
repository.

## What a record holds

The front matter of a record carries these fields, and `scripts/check-design-docs.py`
refuses a record that lacks them.

| Field | What it holds |
|---|---|
| `date` | The day the decision was made, written as YYYY-MM-DD. |
| `status` | `accepted` while the decision stands, or `superseded` once a later record has replaced it. |
| `supersedes` | A list of the records this one replaces, each named by its file name without `.md`. The list is empty when the record replaces none. |
| `superseded_by` | The one record that replaced this one, named the same way. It is empty while the status is `accepted`. |
| `decided-by` | Who made the decision. |

The body has three headings. "The decision" states what was decided. "Alternatives considered"
states what else was weighed and why it was not chosen. "The reason" states why the
decision was made.

## When a decision changes

When a decision changes, a new record is written for the new decision. The old record
is marked `superseded`, and its `superseded_by` names the new record. The new record's
`supersedes` names the old one. The old record's text is never edited to agree with the
new decision, because it is the evidence of what was decided and why at the time. The check
refuses a superseded record that names no successor, a successor that does not exist, and
a link that the record at the other end does not return.

A decision that was only ever proposed, and never acted on, does not need a record
of its own. The record of the decision that was made says what it replaced.

## Words that have been retired

A record quotes a retired name only to map it to its replacement, and marks that
line so that `scripts/check-retired-terms.py` allows it. The [glossary](../glossary.md)
lists each retired name beside the word that replaces it.
