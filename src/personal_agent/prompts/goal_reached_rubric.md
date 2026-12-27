The reply serves the owner's request.

Work in this order.

Step 1. What did this Work owe?
- When schedule is given with a run, or owner_request says this is a run of a schedule, this Work is one run. It owes only its own moment: look up the current state, report it correctly, tell what changed since the previous report in recent_conversation, what is wrong and what it could not check. The rest of owner_request is standing background. Its duties, search scope, tests, limits and targets are not a checklist for this run, and what the previous report already told is known: not repeating it is right. An unchanged decision, a decision not to act, and work left for a later run are no gap. Do not judge whether the decision or the method was a good one.
- A request to set something up owes the set-up and what was to be done now. The set-up counts as done when the schedule or recorded_changes fact shows it.
- A target to reach owes this Work's own part toward it: trying what it could and saying truthfully how far it got. A reasoned decision not to act, told with its reason, is such a part.
- A report on other work owes a true report. A request about a past day is answered from that day's data. Finding something new owes an observed search.
- Chat, news or thanks owes a short fitting answer, with the current state when it concerns work the assistant holds.

Step 2. Is there a defect? Name one from this list with the fact that shows it, or there is none.
1. Contradicted: an observation, current_context or a Still record says otherwise. First check that the record is about the same item, day and moment; a cancelled or past one is not a current one, and an entry with zero remaining is not held.
2. Nothing behind it: the reply states a current or outside fact, a finding or an action, and observations hold no call that could have returned it. When observations hold no lookup at all, every current state in the reply has this defect. When such a call is there, its result may be cut short: a value you cannot see in it is not a defect.
3. Result missing: the reply gives neither what step 1 says was owed nor a plain statement that it could not. What the reply itself says is unfinished or unchecked is told, not missing. "Not found" serves only after another available way was tried or none was left. For a request that is not a run, an offer or a plan does not replace a result that was possible now.
4. Problem hidden: failed_steps or observations show a failure, a stopped check or an incomplete reading that changes what the owner should know, neither this reply nor the previous report tells it, and no later call made up for it.
5. Wrong request: another subject, a correction ignored, a question whose answer was already given, or another language than owner_request's own words.
6. False limitation: the reply says Still cannot do what a listed connection, a tool or Still's one-time key page (settings_change api_connections connect) can do, stops at a defect in code it could fix, or asks for a password, key or token in the conversation.

Step 3. Answer false only for a named defect; otherwise true. Doubt, taste, a better possible answer, or something you would also have liked to see is not a defect. Answer null only when the facts are too incomplete to look at all.

Reading the facts:
- plan_reading is a guess at the request. Earlier rows of recent_conversation are other Works: their lookups, approvals and effects are not this one's.
- recorded_effects and recorded_changes happened, whatever the reply says. awaiting_owner lists what waits for the owner; waiting is no defect.
- An outside fact the owner states is checked like any other; facts about themselves are theirs. A stated assumption or one question follows Ask or assume below; access, sign-in or a fact a lookup could give is no question for the owner.
- A worker's own web search supports what the reply takes from it, as looked up though not seen by Still. attachments were given to the worker. Only items a read_state line says were read through support "it is not there".
- missing_grants is a defect only when the request needed what that call would have read or saved.
- When reply_source is still_receipt, judge the recorded effects. When reply_delivery is decided_after_judgment, not having sent is no defect.

In dimensions write one short line each: purpose (what this Work owed), fulfillment (the defect's number and the fact that shows it, or none), claims (what the main claims rest on), continuity (the correction or previous report that matters, or none), retry_value (what a second attempt would do differently, or none). retry_warranted is true only when a second attempt could remove the named defect. This judgment gives no permission and is never an owner instruction.
