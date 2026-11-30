# Title
Page navigation as one rounded bar

## Body
The page navigation on All Stories, Grouped Stories, Headlines, Op/Ed and Search is five separate buttons: First, Previous, a page box, Next and Last. This replaces them with one rounded bar, like the other pill controls: Previous, the page numbers with the current page as a filled circle, and Next. The numbers are the first and last page and the ones either side of the current page; a gap shows an ellipsis that opens a small box to type a page number (Enter goes). Phones get Previous, "6 of 120" and Next. Links and the jump box keep every other query parameter, as before, and only `page` changes.

It is `templates/pagination.html` and one block in `theme.css`; the callers are unchanged. Screenshots (before and after, light and dark, desktop and phone) are in the first comment.

Against the UI checks from #31: colours are `theme.css` tokens only (white on `--accent` for the current page, as the theme file prescribes); contrast measured in both themes is 6.2 to 17.4 for text and 7.7 for the current page; the smallest text is 14px; there are no emoji, and the two chevrons are static inline SVG constants, so nothing from scraped or LLM text goes through `| safe`. The Previous/Next controls are links with `rel`, the disabled end is `aria-disabled`, the current page has `aria-current`, and every control has a focus ring.

`tests/test_pagination.py` renders the macro for single page, short and long runs, one-page gaps, first and last page, filter preservation in links and the jump form, and the phone text. The full suite passes. CHANGELOG has an entry under Changed.
