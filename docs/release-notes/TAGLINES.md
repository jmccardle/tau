# The tagline

A minor or major release's notes open with a tagline as an epigraph, with no explanation:

```markdown
# τ 0.19.0

*"<tagline>"*

<the notes>
```

The practice comes from τ 0.12 through 0.15 (`git show v0.15.0:docs/RELEASING.md`, "The
tagline"), where the same list was also shown under the τ in the terminal UI. The rewrite in 0.16
did not carry that display (D23 §7), and 0.16.0 through 0.18.2 carried no tagline. From 0.19.0 the
list lives here and is used for release notes only.

Two rules: the list only grows at the end, and a tagline is 50 characters or fewer.

## Writing the next two

About two per minor or major release, one from the owner and one from the AI contributor; a patch
release draws from stock. Do this before the version bump.

1. **Read the tail.** If the list already grew this cycle, draw from the unused ones.
2. **Pick a category**: philosophy, hacker lore or jargon, comedy or memes, AI current events.
   Read the last four taglines, judge them, and choose at random among the least represented.
   The categories are not stored anywhere, and must not be: a table turns the reading into a
   lookup, and the reading is the step.
3. **Ask the owner**, naming the category. Offer no candidates.
4. **The AI contributor writes its own** in a separate context that knows the release. It picks at
   random among ponder and recite, web search, news search and changelog review, does that one
   thing, and returns one candidate. Snark as high as it goes.
5. **Reveal it only after the owner's lands.** Both are appended. The owner picks which ships, and
   if they do not say, theirs does.
6. **Record the shipped one** in the ledger below.

## The list

1. a coding agent you can take apart
2. your loyal automaton
3. hackity hack hack
4. back in my day, we'd code by hand
5. the superior circle constant
6. Ask me about making an extension!
7. git commit now or cuss later
8. does NOT run on electron
9. yes, TUIs are cool in 2026
10. write new values on new tablets
11. Sussman sat hacking at the PDP-6
12. hack safe. Or don't, I'm a TUI, not a cop
13. overly attached agent harness
14. self-host your own 20x plan
15. one must imagine Sisyphus's agents happy
16. I think, therefore I raise
17. There was no choice but to be pioneers.
18. RTFM? I generated the FM
19. What did Ilya see? We'll never know
20. 20 new models this month. Still a 401.
21. before enlightenment: chop wood, carry water
22. after enlightenment: chop wood, carry water
23. No agent steps in the same context twice
24. Set your switch to "more magic"
25. no model configured. Finally, zero hallucinations

## Ledger

| release | tagline |
|---|---|
| 0.11.0 and earlier | none |
| 0.12.0 | I think, therefore I raise |
| 0.13.0 | There was no choice but to be pioneers. |
| 0.14.0 | What did Ilya see? We'll never know |
| 0.14.1 | 20 new models this month. Still a 401. (stock) |
| 0.15.0 | not recorded |
| 0.16.0 to 0.18.2 | none |
| 0.19.0 | Set your switch to "more magic" |
