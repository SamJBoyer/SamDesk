# Completed tickets open in the Selkies page

## Issue

Pressing a finished ticket called `webbrowser.open` inside the operator image. That image has no browser, so the press only logged `No browser available to open the pull request`. The browser the operator is looking at is the Selkies page.

## Change

`CursorCloudFactoryFE` is still the board for both factory nodes. A complete-column press opens a page only when that row is `finished` and the pull URL is http(s) with no credentials. When `SELKIES_WEB_ROOT` has an `index.html`, the board adds `samdesk-open-hook` to that page and writes `samdesk-open.txt` beside it. The script opens the pull on the press. A press that is not a successful run closes that tab. A process with no Selkies page still uses `webbrowser.open`.

The script is absent from a page that is already open. The first time the hook is added, refresh the SamDesk tab. The log line is `Refresh the SamDesk page so a finished ticket can open its pull request` on `CursorCloudFactory.frontend`, and the successful ticket's hover says `refresh the page · open pull request` until the next start. Pytest does not rewrite the live page unless `SAMDESK_OPEN_ROOT` points at a temporary one.

## Notes

No new public method. Dismiss is unchanged. `docs/robots/ROBOTS.md` was not edited.
