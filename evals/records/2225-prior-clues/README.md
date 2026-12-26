# 2225: did earlier records already hold a clue to the requests Still misread?

Status: **stop; no comparison experiment.** 9 of 45, and the rule told to the owner beforehand asked for 15.

For the 45 misread cases of #2212, a strong model saw every earlier owner message and the saved facts current at that
moment, and named clues to the right reading. The agent read each named clue and set the final class, only ever lowering it.

## Result (counts only)

| Clue to the right reading | Cases (45) | Already served without any help in #2212 (`gpt-6.2-sol`, plain) |
| --- | --- | --- |
| Strong, from earlier records outside the conversation shown | 9 | 4 |
| Strong, but only in the conversation already shown | 17 | 14 |
| Weak | 16 | 7 |
| None | 3 | 1 |

At most **5** of the 45 misreadings were both missed by the stronger model and settled by an earlier record. #2212 asked for 7.
Two of the 5 are one pattern: "tomorrow" said just after midnight. The other three are a shop used before, a page the owner had
named before, and a remark that repeated an earlier complaint.

**The reading by hand decided this.** The model alone called 15 cases strong in at least one pass and 14 in both, which would have met or
nearly met the rule. Six were lowered: the clue shared the subject and did not point to the meaning, or the conversation already
held it. Counting all 15, 9 of the 45 were both missed and claimed, before any loss from finding or using the clue.

## What it shows

- Most misreadings a strong model still makes had no earlier clue that settled them.
- In 7 cases some record pointed to another reading, so more past text can also mislead.
- One case repeated a mistake although the right fact had been saved six days before. There the fact existed and did not
  shape the answer.

## Limits

- The finder knew the answer, so these are upper bounds.
- Only the owner's messages and saved facts were searched. Calendar, holdings, reservations, settings, location and Still's own
  replies were not, and may hold clues for some of the weak cases.
- The classes are the agent's, not the owner's.
- The cases run from September to mid December 2026. Rules added since are not reflected: the date rule in
  `prompts/ask_or_assume.md` dates from 2026-12-08, after the midnight cases.

## Look again when

there is a larger set of misreadings from the current version, or a count that includes calendar, holdings and settings
at the time of the message.

Evidence class: local operating observation of past records, read by a real model and by hand; no live effect was observed.
90 calls to `gpt-6.2-sol` (medium) on the owner's Codex subscription. Records, cases and clues stay in the local eval home.
