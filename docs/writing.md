# Writing for Backbar

This page says how Backbar's prose is written: documents, design pages,
rules, the words on a page and the messages a tool prints. The reader is
capable and interested, and is often not a programmer. The owner set these
rules by correcting drafts, and each rule below comes with the draft that was
corrected.

## The rules

1. **One sentence says one thing about one subject.** Start the sentence with
   the thing the sentence is about. Split a sentence that needs "because",
   "which" and "and" to hold together.
2. **Recast an unclear sentence. Do not patch it.** When a reader could ask
   what "it" refers to, the sentence has two subjects. Rewrite the sentence
   around one of them. Repeating the noun in every clause removes the doubt
   and makes the sentence clumsy.
3. **A pronoun refers to the subject of its own sentence.** "A card works
   until a sysadmin withdraws it" is clear. A pronoun that reaches back to an
   earlier sentence, or that could mean either of two things, is not.
4. **State a limit as what the thing only does.** A reader takes in "only"
   faster than "never … outside" or "never … unless".
5. **Do not describe a Backbar component by what it does not do.** "The
   gateway does not repeat a restoration of access" reads as a missing
   feature, and leaves the reader asking why not. Say what has happened and
   what the reader can do. A plain "does not" about anything else is fine:
   "Individual access does not make a person staff" is clear as written.
6. **Use the plain verb for what happens.** Settings define, a page shows,
   Interlock refuses, a sysadmin withdraws. Avoid a verb that could mean
   something else, such as "make" for "define".
7. **Do not use a figure of speech to carry a rule.** Say the rule. A metaphor
   that the reader does not share explains nothing. Backbar's access model has
   one agreed picture, the hospital building, and a rule is still stated
   plainly beside it.
8. **Shorten by cutting explanation, not by cutting the subject.** Say
   what is true and what to do. Leave out how the design was reached and
   reassurance.
9. **Use Backbar's names**, and Australian English.

## Before and after

| Draft | Corrected | Rule |
|---|---|---|
| A card never opens anything outside its own app. | A card only grants access to its specified app. | 4 |
| A card never opens anything outside the card's own app. | A card only grants access to its specified app. | 2 |
| A guest deletes the guest's own details. Deleting the details signs the guest out on every device and removes the guest's passkeys. | A guest deletes their own details, which signs them out on every device and removes their passkeys. | 2, 3 |
| The link never works for a different address. | The link only works for the invited address. | 4 |
| No role and no page makes a sysadmin, because only the server's settings do. | Only the server's settings define who is a sysadmin. No role or page can. | 1, 6 |
| A role never opens another role's pages, because roles are not a ladder. | A role only opens its own pages and the User pages. A senior role does not include the pages of a junior role. | 4, 7 |
| The gateway does not repeat a restoration of access, so an address restored since the backup can be suspended again. | If an administrator restored access for an address after the backup was taken, that address is suspended again, and access can be restored again on the person's page. | 1, 5 |
| A sign-in never outlives the reason for it. | A sign-in ends at the next request once the last role behind it is taken. | 1, 7 |

## Checking a draft

Read each sentence alone, as if the sentences around it were missing. A
sentence passes when a reader could say what it is about and what it claims
without looking elsewhere. Rewrite a sentence that fails, and then read the
paragraph once more for sentences that the rewrite made repetitive.

The owner has given standing approval for all wording. Check each message
against what the reader will see. A change to what the product does still
follows the [decision tiers](charter.md#decision-tiers).
