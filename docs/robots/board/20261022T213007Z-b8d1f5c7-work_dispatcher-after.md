# WorkDispatcher after field

Task note, not a function card.

**Issue.** Serial work needs a predecessor on the WORK hash. Tickets already write `Depends-on: #N` in the body; the dispatcher only forwarded title and instructions.

**Change.** `send_ticket` copies `parse_after(ticket.body, ticket.name)` onto the WORK contract as `after` when that token is present. The Scheduler reads that field (and still parses the instructions if the field is missing).

- module: work_dispatcher_app
- signature: WorkDispatcher._on_ticket_pressed / send_ticket
- when: Dispatching a ticket whose body or title names a predecessor.
