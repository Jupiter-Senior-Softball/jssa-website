# Tests

Plain Python scripts — no test framework needed. They feed fake sheet data to
`sheets.py`, so they never touch Google and never send an email.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
for t in tests/test_*.py; do .venv/bin/python "$t" || break; done

# The Apps Scripts, run under Node with a fake MailApp:
node tests/sender/test_sender_script.js
node tests/sender/test_email_counter.js
```

What they cover:

| File | Checks |
|---|---|
| `test_cancellation_league.py` | League game day: who's scheduled, the email cap, managers first, the backup account, the wording |
| `test_cancellation_pickup.py` | Pickup game day, and that yesterday's roster is never mistaken for today's |
| `test_cancellation_send.py` | The 100-then-backup split, the website banner, and the no-sending-twice guard |
| `test_cancellation_page.py` | The `/admin/cancel` page: sign-in required, correct counts, and that nothing sends unless CANCEL is typed |
| `test_cancellation_practice.py` | Practice mode: email goes to one address, banner is real, schedule untouched, practising never blocks the real send |
| `test_cancellation_preview.py` | The on-page preview matches the real email exactly, and reads correctly before anything is typed |
| `test_cancellation_logging.py` | Every reason an email didn't go out writes a different, readable line to the log |
| `test_cancellation_wording.py` | The board-editable email wording: today's text unchanged when there's no tab, an unreachable sheet falls back instead of failing, the sheet's wording wins and applies to the next cancellation, the page can tell which of the two is in use, and the optional reason/location/games pieces vanish cleanly |
| `test_cancellation_cc.py` | The always-CC address: read from the settings tab (default `jssagames@gmail.com`, blank = off, a bad value ignored and reported), handed to each sender only when set, free on the main account and one extra send per message on the backup |
| `test_sender_url.py` | A wrong sender address is caught before the button is pressed, and a 405 explains itself |
| `test_team_calendar.py` | The per-team calendar file (times, cancelled games, steady IDs when a game moves) and the "Add to my calendar" button on the Schedule page |
| `test_pickup_blackboard_post.py` | The pickup-games sign-up card is a Blackboard post: added once, turns off and on, can be edited, can't be deleted, and the homepage has no built-in copy |
| `test_blackboard_order.py` | Blackboard posts are reordered with Move up / Move down, and the admin list is in the same order as the homepage |
| `test_roster_button.py` | The "rosters are posted" button hides under a cancellation banner |
| `test_division_rules.py` | The division rules portal: the portal gate, posting and editing a division's rules, the season rollover, what members see |
| `test_division_rules_sheet.py` | The rules sheet itself: row indexing, header order, one current season per division, the `##` heading format |
| `test_member_divisions.py` | Moving a member's division: exactly one cell is written, always the Division column, and every guard refuses rather than writing the wrong row |
| `test_past_seasons.py` | Past Seasons archive: saving and refreshing a season without duplicates, seasons kept apart, standings rebuilt from archived scores, the live pages never mistaking an archive tab for a live one, the public page and the admin page |
| `test_notice_shutoff.py` | Weather banners coming down by themselves: the 1:00 PM Eastern default, the poster's own time, a late post, summer/winter clocks, a cached banner vanishing on time, changing or clearing the time, and the admin form and dashboard |
| `test_announcement_hours.py` | Announcements turning themselves off after a number of hours: the Site Settings default, the poster's own number, bad input, changing it later, turning one back on, and the admin form |
| `test_schedule_order.py` | The public schedule lists games by date, then 9:00 AM before 10:30 AM, whatever order the sheet rows are in |
| `test_manager_portal.py` | The manager portal: sign-in needs only the last name + team of the player marked manager (honor system: no email asked, none needed; too many wrong guesses locks briefly), a manager sees only their own team's games, the lineup is checked and saved in batting order, subs come only from the division's other teams, the next game starts from the last lineup, and the print sheet appears only after a lineup is saved |
| `test_manager_stats.py` | Post-game stats: numbers entered from the score sheet in the sheet's column order, bad numbers refused (hits over at-bats, extra-base hits over hits, non-numbers, over 99, players not in the lineup), one saved row per player and never duplicates, a played game can still have stats entered, runs that don't match the final score only warn, and the team's season totals and averages add the saved games up |
| `test_league_leaders.py` | League leaders: only the current schedule's games count, a hitter needs enough at-bats to lead the batting average, ties share a place (and can't make a card endless), anyone a manager hid is never listed, the page stays dark until switched on or previewed with `?leaders=on`, numbers can be turned off, and a manager can only change their own team's choices |
| `test_player_links.py` | Private player links: a manager creates one long random link per roster player (existing ones are never changed), a player sees only their own stats through it with no sign-in, the page is kept out of search engines and never cached, made-up links are "not found", "Make a new link" kills the old one at once, and no manager can create or change another team's links |
| `test_manager_links.py` | Private manager sign-in links and the manager guide (open without sign-in, linked from the email, sign-in and games pages): each team has its own secret address and the manager still types their last name; unknown links are not found; a link only opens its own team; a new link signs the old session out; the board emails each manager only their own link (test mode, off-switch, missing email honored); the general page can be turned off |
| `test_live_scoring.py` | Live scoring: needs a saved lineup, carries the batting order and any saved numbers, saves running totals through the same checks as the stats form, CSRF for managers, works through the scorekeeper link, serves its offline helper |
| `test_photo_reader.py` | Photo reader with a fake AI client: matching names to the lineup, blanking unreadable numbers, friendly errors (refusal, bad key, busy, no signal), button hidden without the key row, CSRF, daily cap, scorekeeper path; a photo read never saves |
| `test_commissioner.py` | Commissioner link: lists every team, opens any team, wrong/changed/missing code is not found, changing the code signs out, logout returns to the list |
| `test_team_dashboard.py` | Team averages, record, division table (2-game minimum, ties share a rank), no other team's players shown, shared team page link: no sign-in, change/replace/turn off, CSRF |
| `test_send_player_links.py` | One-click email of each player's own link: one email per person with only their link, no addresses shown, no-address players listed by name, test mode and off-switch respected, CSRF, 3 sends/day, Share button |
| `test_manager_isolation.py` | Manager, scorekeeper and player pages are a separate area: no site menu, no Board Portal or Home link, and a manager sign-in never opens the admin area |
| `test_portal_activity.py` | Board view of portal use: sign-ins, lineup saves, prints and stats saves are logged (failed sign-ins are not), and the tracker shows who has been in, saved a lineup and printed for today and the next week |
| `test_easy_stats.py` | Easier stats entry: the form says AB + H is enough and jumps between boxes; the team's private scorekeeper link (create, replace, turn off) opens only that team's stats forms with no sign-in; the board tracker shows who owes stats; reminder emails go only to managers who set a lineup but didn't enter stats, honoring the email off-switch and test mode |
| `test_leaders_sample.py` | The sample League Leaders page (made-up players): always available without any switch, reads no sheet, clearly labelled, shows every division and category, identical on every visit, only made-up names, runs through the same maths as the real page, and the real page is still dark until switched on |
| `test_scores_page.py` | Admin Scores page offers only played games that need a score; Cancelled/Postponed and future games are hidden and a cancelled game cannot be given a score |
| `test_results_order.py` | The Results page: newest day first, and 9:00 AM above 10:30 AM within each day |
| `test_schedule_editor.py` | The schedule editor: its own Schedule Password, moving a game to Maplewood, only changed cells written, stale/scored/invalid edits refused, adding a game in a spare row, the change log |
| `test_pickup_league_mark.py` | A player marked "League" on the pickup schedule (in a league game that day) is not counted as signed up for pickup on the website |
| `test_member_divisions_page.py` | The `/admin/divisions` page: sign-in required, the member and board lists, and what gets passed through on save |
| `test_rehearsal.py` | A practice run reports the real headcount and warns when the quota wouldn't cover it |
| `test_partial_send.py` | A failed send names everyone missed and does not lock out the day; a successful one still does |
| `sender/test_sender_script.js` | The Apps Script itself: batching under Gmail's 50-per-message limit, partial failure, quota refusal |
| `sender/test_email_counter.js` | The Email Send Counter reports Gmail's own remaining quota, not a Sent-folder tally that hides BCC |
| `test_demo_page.py` | Sample pages open without sign-in, are marked as samples, show only fake data, touch no sheets |
