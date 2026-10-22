# Lamp consistency

Task note, not a function card.

**Issue.** Connection lamps did not share a language. Git painted a static blue while a repo check was in flight, and orange on a rate limit. WorkDispatcher copied the status-line color onto its lamp, so a dispatch turned the GitHub lamp blue. CloudRemote's machine lamp followed order failures and blinked while an agent booted. Ticket rows on WorkDispatcher, Merge Manager, PRManager, and both factory columns each carried their own lamp.

**Change.** `connection_lamp_color` is the only remote-connection lamp. Unreachable is red, connected is green, a check in flight pulses blue, and no target stays grey. Git still paints orange when GitHub rate-limits the check. Ticket rows no longer draw a lamp. A failed WorkDispatcher ticket keeps its reason on the row tooltip. Factory order status stays on that same tooltip (`died`, `cancelled`, `in progress`). Merge Manager rows stay disabled while an agent is fixing; the status line still says so. CloudFactory shows a lost Redis link on the column labels. CloudRemote's machine lamp is the connection lamp: green when the registry answers, red when it does not.
