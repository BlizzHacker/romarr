# ROMarr UI Consistency Guide

Use System → Update as the reference for shared controls, cards, spacing, and wording. System → Status shows how to apply those patterns to a page with different content. Compare the actual renderer and styles before changing the next page.

## How to Work Through a Section

- Take one page at a time. Start with wording, alignment, spacing, and shared controls. Finish the first pass across the related pages before taking on deeper behavior changes.
- Trace each control, status, and conditional message to its handler and data. Use what the app actually does to write the label. Check the configured, unconfigured, unavailable, and empty states where they apply.
- Reuse existing markup helpers and CSS when controls behave the same. Keep page-specific ordering, actions, and layout where the content needs them.

## Layout and Wording

- Match Update’s card padding, header alignment, vertical rhythm, and control spacing. Let help text use the available card width. Let text wrap naturally and keep short status phrases such as “Not configured” together.
- Compare desktop, phone portrait, and phone landscape with Advanced open. Check 320 px as well as normal phone widths. Wrap or stack actions within the card when space runs out, keeping their alignment and reading order.
- Use title case for section headers, larger bold subheadings, and action labels. Keep help text short and in sentence case. Put the action or result first, and use details that help the user act.
- Keep related actions together. Status groups backup, list export, and frontend export in one card with spacing between groups. It keeps the Connections setup order and sorts Sunshine’s supported platforms by displayed platform name, with each emulator beside its platform.
- Use the installed channel and Update’s date formatting for version details. Show the release version for Stable and the available build date for Nightly, Alpha, Beta, and Release Candidate. Keep the About links directly below the metrics.

## Controls and Advanced

- Match Browse Releases by Channel for ordinary buttons. Use the shared gray ghost style with a muted accent border on hover. Reserve bold accent-colored text for actions that need emphasis. Use theme tokens for accents, borders, backgrounds, and text so the controls follow the selected theme.
- Match the same style for native dropdowns. Return them to the neutral appearance after a selection, even with the pointer still over them. Preserve keyboard focus visibility and allow the hover accent on the next interaction.
- Use the shared Show Advanced and Hide Advanced controls wherever the page participates in the shared mode. Keep the toggle in the same position across states, persist the preference through the shared app setting, and reflect it in the label and expanded state. Give the content a page-appropriate heading, such as Advanced Options on Status.
- Use native semantics where possible. For pages or controls that have a no-JavaScript view, verify its supported actions in that view. The shared app-wide Advanced setting belongs to the JavaScript app, and standalone previews only change their own view.

## Review the Result

- Pin the revision and use [Playwright for Python](https://playwright.dev/python/docs/intro) to compare the rendered page with Update. Follow the installation guide to set up pytest and the browser binaries. Start with targeted checks for the page and any shared controls touched. Verify enabled, disabled, hover, keyboard, selection, and mobile wrapping states as applicable.
- Use safe sample data in HTML previews. Show Advanced open for review when asked, and make simulated actions clear. Check live behavior through the real app renderer before drawing conclusions from a preview.
- Keep this guide current when a later page confirms a reusable pattern. Record page-specific work with that change.
