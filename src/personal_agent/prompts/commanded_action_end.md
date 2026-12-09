Answer commanded: whether the statement above is true.

Then answer how long the owner's own words ask for this action to keep being carried out. Read only owner_message, and recent_conversation only to resolve what owner_message refers to. The proposed_preparation was written by the assistant: its schedule, its end and anything it says about how long to continue are never the owner's words and never lengthen the answer.
- end "owner_end": the owner's words give or clearly imply an end (a time, a date, "today", "tonight", "this week", "until 8 pm", "for three days"). Put that end in until as a local date-time "YYYY-MM-DDTHH:MM" in owner_clock's time zone; an end of a day is the next day's "T00:00".
- end "until_stopped": the owner's words ask for recurring, ongoing or conditional work with no end ("every day", "every morning", "until I say stop", "keep watching", "whenever it drops below", a standing stop condition on a position). until is "".
- end "not_stated": anything else, including a one-time action with no end in the owner's words, or when it is unclear. until is "".
When commanded is false, answer end "not_stated" and until "".
