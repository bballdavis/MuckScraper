# Title
Apply the saved theme and sidebar state before first paint

## Body
Sits on the page navigation PR (#PAGINATION_PR): this branch contains that commit, so its diff shows both until that one merges.

Each page applies the saved theme from a script at the end of the page, so a dark-theme reader gets a light page that flips to dark. `static/js/theme_toggle.js` already does this in `<head>` for the settings and profile pages; this loads it there on Headlines, All Stories, the story, article, Op/Ed, editions and login pages and deletes each page's own copy of `applyTheme` / `toggleTheme` (the file defines the same `toggleTheme`).

It also sets `html[data-sidebar]` from the saved menu state. `feed_header.css` already keys the top bar's offset on `:root[data-sidebar="collapsed"]` and its comment says the attribute is "set in <head> (theme_toggle.js)", but nothing sets it. So a collapsed sidebar paints open and slides shut once `sidebar_script.html` runs at the end of the page, dragging the centred search with it. `sidebar_styles.html` now collapses the menu from the attribute (desktop only; phones start closed) until the `.collapsed` class takes over, and `sidebar_script.html` removes the attribute at that point.

Checked in headless Chromium against a bootstrapped install: dark and collapsed from localStorage hold on Headlines and All Stories after load with no console errors, the attribute is gone after the hand-over, `toggleTheme()` flips and saves the theme on both pages, and an expanded state loads at 240px. `tests/test_first_paint.py` checks the head script order, that the copies are gone, the attribute logic, and that no full page calls `toggleTheme()` without the script. The full suite passes. I did not change Admin Tools or the fetch page, which keep their own theme code. CHANGELOG has an entry under Fixed.
