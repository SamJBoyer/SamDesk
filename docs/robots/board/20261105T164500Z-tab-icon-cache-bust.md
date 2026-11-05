# Tab icon cache bust

## Issue

After `20261105T161835Z-tab-icon.md` the served page had a valid `favicon.ico`, but a browser that had already opened `http://127.0.0.1:8082` kept showing the globe. Browsers keep favicons in a store apart from the HTTP cache and reuse a remembered "no icon" result for an unchanged icon URL, so a hard refresh does not help.

## Change

`source/docker/brand_tab.py` now links and lists the icon as `favicon.ico?v=<digest>`, where the digest is the first 10 hex characters of the SHA-256 of `source/docker/samdesk.ico` (`icon_version`). A new mark gets a new URL. Re-running the script replaces the earlier `<link rel="icon">` instead of keeping it.

The title patch also covers backtick quotes. The built `selkies-core.js` writes ``document.title=`Selkies` ``, which the earlier pattern (`'` and `"` only) did not match. The manifest fetch hid it, but the tab read `Selkies` until that fetch finished.

`tests/test_brand_tab.py` checks the versioned link and manifest source, the backtick title, and that a second brand pass with a different icon leaves one link with the new digest.

## Notes for a later ROBOTS merge

`docs/robots/ROBOTS.md` was not edited. The served icon URL is `favicon.ico?v=<digest>`; the bare `favicon.ico` path still answers.
