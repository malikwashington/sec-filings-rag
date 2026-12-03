# Redesign the ask page

## Fixed decisions

- `/` holds only the question form. Keep the examples and rounds dropdowns.
  Leave out the company picker, filing checkboxes and period field.
- Keep the `POST /api/ask` body as today. Send the question, submission id,
  `tickers: []`, all forms from `/api/options`, `period: ""` and the selected numeric `rounds`.
- Keep polling. When the poll finishes with a question id, open
  `report.html?id=<question_id>` in the same tab.
- Keep each existing id once: `question`, `question-count`, `rounds`, `examples`,
  `ask`, `model-line` and `status`. Use Title Case for link and button text,
  with the existing retry label `Ask again` kept as specified.

## Design

- Use the report's sticky dark Eliza bar. Put the theme's inline white logo on
  the left and centre “Internal Filing Brief (DEMO)” across the full bar.
- Copy the colours and local font stacks from `web/report/themes/eliza.json`
  into CSS custom properties as in `reportStyles`. Use primary `#251a18` for
  the bar, accent `#b11e4c` for Ask, and surface `#fdfdfc` on page `#f4efeb`.
  No external hosts, CDNs, libraries, font downloads or runtime theme fetch.
- Centre a card with a maximum width of 46rem. Start with a heading and a
  one-line intro, then a large textarea. Keep its count visible and give it a
  warning style near the limit. Show the validation message when it goes over.
- Place examples and rounds side by side. Choosing an example fills the textarea.
  Under rounds, show a small muted `#rounds-hint` on load and on every change.
  Export `waitWords(rounds)` from `page.mjs` and call it with `Number(rounds.value)`.
  It uses the same low and high estimates as `statusWords`, scaled by rounds with
  a 10 s floor. For one round it reads exactly “Usually 10 to 20 seconds.”
- Make Ask full width and keep it disabled until the question is valid. In
  `#question`, Ctrl/Cmd+Enter calls `preventDefault()` and `ask.click()` so
  the shortcut respects the disabled button. Keep the model line below it.

```html
<button id="ask" type="submit" disabled><span id="ask-spinner" class="spinner" aria-hidden="true" hidden></span><span id="ask-label">Ask</span></button>
```

- From submit through polling, lock the controls, set `aria-busy="true"` on the
  form, show the spinner and set `#ask-label` to “Asking…”. On finish, hide the
  spinner, remove `aria-busy`, unlock the form and restore the label and validation.
- Keep the status panel live with `role="status"`. Style `#status` by `data-tone`:
  `busy` for `asking`, `error` for `error` or `done_failed`, and `""` otherwise.
  A submission error leaves the message visible and the question editable for retry.
- Label each control and associate the count and wait hint with their fields.
  Keep keyboard focus visible and stop spinner animation for reduced motion.
  On narrow screens, stack the dropdowns and let the title wrap clear of the logo.

## Tests

- In `tests/web/page_logic.test.mjs`, check the exact hint for rounds 1–5
  against the status estimate, including its floor.
- In `tests/web/ask_page.test.mjs`, cover the ids, example selection, counter,
  hint updates, shortcut, disabled states, request body, spinner and label,
  status tones, retry after failure and same-tab navigation.
- Check the bar and form at phone and desktop widths, with keyboard focus and reduced motion.
