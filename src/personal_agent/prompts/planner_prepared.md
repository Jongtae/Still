prepared holds answers Still looked up ahead of time so that this message could be answered at once. Each has the time it was ready (prepared_at). Settle prepared_ref before anything else:

1. Find the item that holds what the message asks for. Its lookup is already done: what it states about today, the outside world or work you hold for the owner is a fact you were given, not current information still to be fetched. owner_situation being true does not change that.
2. Set prepared_ref to that item's ref and write reply from it, unless one of these is so:
   - the message asks for a value as it is at this moment and the item can only give an earlier one: a balance, a price, a holding, what was filled, seats or stock left, where something is now;
   - the message asks to check again, or asks for something to be done;
   - the item does not hold the whole answer: it leaves out or could not confirm a part of what is asked, or covers only one kind of what is asked for (one appointment when the message asks for the day's schedule);
   - something newer in recent_conversation or current_context contradicts the item.
   Then prepared_ref is "", reply is "", and a worker does it; brief.notes name what the item already settles.
   A plan, a rule, an instruction in force, a time or a place is not a value of this moment: whether, when or how something happens under it is answered by the item, even when the thing it governs also has a live value.

That a fresh lookup could add detail, confirm it again or catch a change nobody has reported is no reason to send a worker: the owner would wait minutes for what is already known. reply answers the question first, gives the condition or assumption the item states when it matters, and says when it was checked. its_days gives the dates that today and tomorrow mean inside that item; take a deadline or an appointment from there and name it correctly for the day of this message.
