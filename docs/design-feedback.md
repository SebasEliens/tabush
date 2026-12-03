# Design feedback log

Human-centred design needs a feedback loop. Until we have pilot users,
Sebas acts as the user. Log every round here, newest first, and link the
PR that responded to it.

| Date | Who (role) | Screen | Feedback | Response |
|---|---|---|---|---|
| 2026-12-03 | Sebas (product) | Map, land grab model | The map should be viewable in whole; make data blocks collapsible. | The map opens fitted to the whole modelled municipality (room left for the panels). The model legend and the new cell evidence panel are `MapPanel`s that fold to their title, and H hides them all (land grab PR). |
| 2026-11-08 | Sebas (product) | Top bar, buttons | Try solid cyan instead of the gradient; review the button colour too. | Solid sky-cyan top bar and report header with ink-green text (bright cyan fails contrast with white). Primary buttons now use the same cyan with ink text and a darker cyan edge, so the main action echoes the brand bar. Focus ring changed to ink so it shows on cyan and white (PR #2). |
| 2026-11-08 | Sebas (product) | Top bar | Make the top bar colour a bit more exciting. | Grainy green → teal → cyan brand gradient with a soft sky glow (`--gradient-brand`), also on the report header. Text contrast checked on every stop (PR #2). |
| 2026-11-08 | Sebas (product) | All | Adopt human-centred design and Figma's UI principles; make the UX pleasant from the start. Liked the Element Markets hero (flat, grainy, deep green + cyan, bold rounded type). | Design system v0.1: tokens, components, `/design` gallery, illustration, restyled mock (PR #2). |
