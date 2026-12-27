# Manager Portal (draft) — how it works

Managers sign in at **/manager** with their **team**, **last name** and **email
address**, then set the lineup for each upcoming game and print a score sheet.

## Who counts as a manager
The **Players** tab the site already reads. The player with a mark (an **X**, or
anything) in the **Manager** column is that team's manager. To sign in, someone
picks a team and types a last name that matches a player marked as manager on
that team. Capitals, spaces and dashes don't matter ("De Luca" = "deluca").

- **New season:** update the Players tab as you always do. Whoever has the X on
  each team can sign in. Nothing else to set up.
- **Co-managers:** put an X on more than one player on a team; each can sign in.
- **Take access away:** remove the X. They're signed out within about a minute.
- A team with nobody marked doesn't appear on the sign-in list.

## Sign-in is the honor system (no email check)
Sign-in is just **team + last name**, matched to the player with an X in the Manager column. There is no email or password: managers all know each other's addresses, so an email check added little, and this is a friendly league. (An email check was tried briefly and removed.) Each manager sees only their own team's pages, and can't open the board area.

## What managers see
- Only their own team's upcoming (unplayed, not cancelled) games.
- Roster with Playing/Out, 11 field positions + Extra Hitter, batting order, subs
  from the other teams in the division.
- A **Print score sheet** button once a lineup is saved.
- After the game, **Enter game stats**: one box per stat per player (AB, R, H,
  2B, 3B, HR, RBI, BB), in the same order as the printed sheet. Blank = 0. Bad
  numbers (more hits than at-bats, etc.) are refused with a plain message. If
  the runs don't add up to the final score on the website, they get a gentle
  heads-up but the stats still save.
- **Earlier games** (with a saved lineup) stay on the page so stats can be
  entered after the game, even once the score is posted.
- **See my team's stats**: season totals and batting averages so far.
- **Private links for your players** (at the bottom of My team's stats): one
  tap creates a private page for each player showing ONLY their own season line
  and game-by-game log, no sign-in needed. The manager copies each player's link
  and sends it to them (text or email). Links are long random strings and the
  pages are kept out of search engines. "Make a new link" replaces one player's
  link and the old one stops working at once. A player never sees anyone else's
  numbers. Links are stored in a **Player Links** tab (created automatically).

## Where lineups are stored
Two tabs on the private control sheet are created automatically:
- **Lineups** — one row per player per game, saved from the lineup page.
- **Game Stats** — one row per player per game, saved from the stats form.
  Season and team totals are just these rows added up, so game-by-game and
  season totals both come from the same data. Nothing to type there.

## Known limits of this first draft
- A saved lineup is tied to the game's date, time and teams as scheduled. If a
  game is moved to a new date/time, its lineup needs to be set again.
- Sign-in is a last name + team, so it is only as private as those two facts.
  It can see roster names and set lineups, nothing else (no emails, phone
  numbers, or admin pages). Eight wrong tries in a row from one device pauses
  sign-in for about 15 minutes.
- Positions are defined in `lineups.py` (`POSITIONS`) if the list should change.
- Stats are tied to the game the same way lineups are, so a moved game needs its stats re-entered.

## Undo
Everything is new files plus one line in `app.py` and a tiny addition in
`sheets.py` (each player's last name). Reverting the pull request removes the
feature; the rest of the site is untouched.

## League Leaders (public page) — switched OFF until you turn it on
Page: **/league/leaders** (division buttons like the other league pages). Shows,
per division: the top hitter on each team, and the top 5 in batting average,
hits, home runs, RBI, runs and doubles (ties share a place).

- **Preview before it's public:** add `?leaders=on` to the address
  (`/league/leaders?leaders=on`). Only you see it; nothing is saved.
- **Turn it on for everyone:** on the Website Controls (or Site Settings) tab add
  a row **Leaders Page** = `ON`. Set it back to `OFF` any time. A **League
  Leaders** link then appears under League Games in the menu.
- **Names without numbers:** add a row **Leaders Show Numbers** = `OFF` to list
  names in order with no averages or counts. Default is ON.
- **Who is listed:** each manager can untick players on **My team's stats** ->
  "Who shows on the League Leaders page?". Unticked players never appear on the
  public page (their numbers stay on the team's own page). Choices are kept in a
  **Leaders Hidden** tab and carry over to later seasons.
- **Batting average** needs at least 1.5 at-bats per game the player's team has
  played, so one lucky at-bat can't top the list.
- **New season:** only games on the current schedule count. When you replace the
  schedule for January, the leaders start fresh with nothing to reset; last
  season's rows stay in the **Game Stats** tab.

## Sample League Leaders page (to show managers)
**/league/leaders/sample** is a copy of the leaders page filled with made-up
players and numbers (every team is "Sample ...", every surname a baseball word),
with a yellow SAMPLE PREVIEW box on top. It is always available (it doesn't use
the Leaders Page switch), reads no sheet, isn't in any menu, and is kept out of
search engines. It is not secret, but it contains no real information; send the
link to managers so they can see what the page will look like. The data is the
same on every visit. It runs through the same code as the real page, so it shows
exactly the layout and rules (ties, qualifying at-bats) the real one will use.

## Making stats entry easy (scorekeeper link, tracker, reminders)
- **Only AB and H are needed.** Every other box is optional; a blank box counts as 0. The form jumps to the next box after each digit (Enter also moves on).
- **Scorekeeper link.** On the manager's *Team Stats* page, "Make a scorekeeper link" creates one private link per team (stored in the **Scorekeeper Links** tab, created automatically). It opens only that team's finished games and the stats form. "Make a new link" replaces it; "Turn it off" removes it. To cut one off yourself, delete its row in the tab.
- **Game Stats Tracker** (Admin dashboard → Fall and Winter League Management): lists each team's games from the last two weeks as *Stats in*, *Stats missing* or *Portal not used*.
- **Reminder emails.** The tracker's "Email these reminders" button emails only managers who set a lineup but haven't entered stats, listing just their own games. It uses the same sender, "Emails Enabled" switch and test mode as the weather emails. Nothing is sent unless you press the button. (Sending automatically every morning would need a scheduled job on Render — not set up.)
- **Undo:** none of this changes existing data. Reverting the pull request removes the features; the extra sheet tab can stay or be deleted.

## Portal activity (who's using it)
Sign-ins, visits, lineup saves, prints and stats saves are logged to a **Portal Activity** tab (created automatically; columns When, Division, Team, Who, Event, Detail). The Game Stats Tracker shows, for today and the next 7 days, each team's last visit, lineup-saved time and print time. Logging began when this was added; failed sign-in attempts are not logged. If logging ever fails, the manager is not affected.

## Private manager links (each team's own sign-in address)
Admin dashboard → **Manager Private Links**. Each team with a manager gets a secret sign-in link (`/manager/t/<long random code>`, stored in the **Manager Links** tab, created automatically). **Opening the link signs the manager in — no last name needed** (the secret address is the key). Teams with no one marked as manager get a link too, so anyone you give it to can run that team. Sign out shows a "signed out" page with an "Open my team again" button. Anyone who has the link can use it, so only send it to the right person; "Make a new link" cuts off the old one.
- **Email the links:** one button creates any missing links and emails each manager *only their own* link (address from the JSSA Players sheet; same sender, "Emails Enabled" switch and test mode as the weather emails). Managers with no email on file are listed.
- **Turn the general page off:** once everyone has used their link, switch off the original pick-a-team page. Then only private links work, and anyone who signed in the old way is asked to use their link. Switch it back on any time.
- **Replace a link:** "Make a new link" on a team kills the old one and signs that manager out.
- **Undo:** turn the general page back on (page above), or revert the pull request.

## Manager guide
`/manager/guide` is a plain-language, six-step how-to (sign in, set lineup, print, enter stats, team stats and privacy, share links / scorekeeper). It needs no sign-in and shows no team information. It's linked from the link email (which also carries a four-step summary), the sign-in page and the games list. To change the wording, edit `templates/manager/guide.html`.

## The Manager Private Links page has its own password
Board members can sign in to the admin area but can't open **Manager Private Links** (which shows every team's link and can email them) without a second password. Set it yourself, outside the code: in the **Site Settings** tab of the website control sheet add a row **Manager Links Password** with the password in the next column (the same place as the Admin Password row; capitals and spaces don't matter). Until that row exists the page is locked for everyone. Unlocking lasts 30 minutes, and five wrong tries lock it for 15 minutes. The links are also stored in the **Manager Links** tab of that sheet, which you can read there at any time.

## Live scoring (phone / iPad): the scorebook
Each game with a saved lineup has a **📱 Score live** button (managers' games list and the scorekeeper's game list). The page is laid out like a paper score sheet: the batting order down the side, innings 1-9 (and extras) across, and a **diamond in every square** showing the result and how far the batter got (a filled diamond = scored a run). Totals (AB R H RBI BB) sit on the right. A scoreboard on top has a row for each team; the other team's runs per inning are entered with the − / + buttons.
- Tap a result for the batter whose square is lit yellow: 1B 2B 3B HR BB K F G E FC SAC. With nobody on base (or on a strikeout) it counts at once. With runners on, a panel shows where everyone is expected to end up (sensible defaults); fix anything, then tap **Looks right**. Runs, RBIs and outs are worked out from that. A play that makes the 3rd out doesn't bring runs home unless it's a home run.
- **League rules built in:** 3 outs per inning; 9 innings plus extras; a **5-run limit** per inning (the inning ends once a team reaches 5) except in the 9th and extra innings. These live in one line (`RULES`) at the top of the page's script (`templates/manager/score.html`) if they ever change.
- It keeps everything on the device, so it works with **no signal**, and sends each player's totals to the same Game Stats the typed-in form uses whenever the device is online. **Undo** steps back one play.
- Open the page once on Wi-Fi first; it is then stored on the device and reloads even with no signal.
- Saving **replaces** that game's stats with the page's totals, so score a game on one device at a time. If stats were already saved, new plays are added on top of those numbers.
- Not yet: pitchers, defensive positions per play, lineup changes mid-game (use Skip batter, then fix on the normal stats form), editing an earlier play (use Undo).
- Plays recorded with the very first (simpler) version of this page are not carried over.

## Photo reader (fill in stats from a photo of the score sheet)
On the game-stats page (manager or scorekeeper link) a **"Fill in from a photo of your score sheet"** box appears **only when** the private control sheet's **Site Settings** tab has a row **Anthropic API Key** (value = the key from console.anthropic.com). No row = no box, nothing changes.
- The phone shrinks the photo, the site sends it to Anthropic's Claude (`photo_reader.py`, official `anthropic` library) together with the lineup names, and gets back AB/R/H/RBI/BB (2B/3B/HR only if the sheet has them).
- **It never saves.** Numbers are only filled into the form; unreadable ones are left blank and rows it is unsure of turn yellow. The manager checks and taps "Save game stats".
- The photo is not stored by the website. Limit: 25 photo reads per team per day, 8 MB per photo.
- Cost is roughly a few cents per photo. Set a monthly spend limit in the Anthropic console.
- **Turn it off:** delete (or blank) the Anthropic API Key row. **Undo the feature:** revert the PR (also removes `anthropic` from `requirements.txt`).
- The reading runs in the background (the page checks for the answer every 2 seconds) because the web server cuts any single request off at about 30 seconds.
- Server-side model fallbacks are not enabled; a refusal or error shows a friendly "type the numbers in" message.

## Commissioner link (Tom's private master page)
Switched on by a row **Commissioner Link Code** on the Site Settings tab: any 4+ letters/numbers (dashes and underscores allowed), no spaces. Longer is safer: a short code could be guessed (guessing is slowed to 8 tries per 15 minutes per device). The page is then `https://jupiterseniorsoftball.com/manager/c/<that code>`: every team, one tap each, opens that team's manager pages (games, lineups, stats, photo reader) with no last name needed. Activity shows as "Commissioner". Sign out returns to the team list.
- The address is the only secret, so keep it to yourself (text it to your own phone, add to Home Screen).
- **Change or switch off:** edit or delete the row; the old address stops working at once and any open session is signed out.
- Not linked anywhere on the website; search engines are told to ignore it.
- Totals written as a dash pair ("5-4" = 5 AB, 4 H) are understood; rows are matched by batting order first, names second (duplicate first names are common). Photo tips: keep the whole right-hand totals area in the picture (not cut off at the edge), hold the phone straight above the sheet.

## Team dashboard, division comparison and the shared team page
On **Team stats & sharing** (a button at the top of the managers' games page; the page has jump buttons Team · Players · Share · Settings):
- **Team summary:** team batting average (all hits ÷ all at-bats), record (from final scores on the schedule), home runs, runs (from the entered stats), and rank in the division.
- **Division comparison:** every team in the manager's division with its team average, games, hits and home runs. **Team numbers only**: other teams' individual players are never shown. A team's average appears once it has **1 game with stats entered** (`TEAM_MIN_GAMES` in `lineups.py`; it was 2 and can be raised again); until then it shows a dash. Subs count for the team they batted for. Stats are only as complete as what managers enter, so the page says "unofficial".
- **Share with players:** the manager makes one link for the whole team (`/team-page/<token>`, no sign-in) and chooses what it shows: just the team average and record, or that plus the division comparison. Changing the choice keeps the same link; "Make a new link" replaces it (the old one stops working) and "Turn it off" removes it. It never shows any individual player numbers; each player's own numbers stay on their separate private player link. The tab **Team Share Links** is created in the control sheet the first time.
- Not built (yet): emailing or texting everyone their links in one click.

## Sending players their links all at once
On the team stats page, **✉️ Email everyone their own link** (above the player list) emails each player **only their own** private stats link (`player_link_message` in `lineups.py`). Addresses come from the member list in the registration sheet, matched by name behind the scenes; **the manager never sees any address**, only "(no email on file)" next to players who have none. Missing links are created first.
- Uses the league's usual sender and respects the same switches as the other emails: the email off-switch and **Test mode** (while Test mode is Yes, everything goes to the test address) on the "Cancellation Settings" tab.
- A manager can do this **3 times a day** (resets on deploy); it needs the sign-in and the page's CSRF token.
- Players with no address: use **Copy**, or **Share…** (appears on phones/iPads and opens the share sheet, e.g. Messages), next to each name.
- Undo: nothing to undo on the site; a sent email can't be recalled, but a player's link can be replaced with **Make a new link**.
- **Games with every number at zero don't count.** If a manager opens a game's stats and saves them all as zero (or zeroes them out later), the team table, the dashboard, the leaders and each player's page leave that game out until real numbers are saved. A zero row for one player inside a real game is kept. (`drop_empty_games` in `lineups.py`.)
- **A failed read never looks like "no stats."** If Google Sheets can't be read for a moment (or the schedule hasn't loaded), the stats pages keep showing the last numbers they read, and the team stats page shows a red note that the numbers may be slightly out of date. Before this, a failed read quietly showed every team at zero. (`_stat_records` / `stats_read_ok` in `lineups.py`.)

## Sample pages for managers (`/manager/demo`)

Public, no sign-in, noindex pages that show what a manager and a player see, using a **made-up team ("Demo Dolphins") and made-up numbers** from `demo_data.py`. Nothing is read from or written to the Google Sheets, and every button just says "This is only a sample, so nothing was saved or sent."

- `/manager/demo` — the Team Stats & sharing page
- `/manager/demo/player` — a player's own stats page
- `/manager/demo/team-page` — the shared team page

To change the sample, edit `demo_data.py`. To remove it, delete the `demo_*` routes in `manager_portal.py`. Test: `tests/test_demo_page.py`.

## Practice area for managers (`/manager/practice`)

A public, noindex, no-sign-in playground using the same pretend team as the sample pages ("Demo Dolphins"). **Nothing is read from or saved to the Google Sheets**, and a manager's real team page is never touched.

- `/manager/practice` — hub with three steps: set a lineup, score a game, see the sample pages.
- `/manager/practice/lineup` — the real lineup page with pretend players. "Save lineup" shows a printable score sheet built from what was typed in; nothing is stored.
- `/manager/practice/score` — the real live scorebook with its save address switched off (`save_url` is empty), so plays stay in the phone's own storage under their own key (`jssa-practice-score`). "Start this game over" clears it.
- The sample pages (`/manager/demo`…) are linked from the hub. A "Practice area" link also sits on the manager games page and the sign-in page.

To change the pretend roster, edit `demo_data.py`. To remove it all, delete the `practice_*` routes in `manager_portal.py`. Test: `tests/test_practice.py`.

## Two phones scoring the same game
A game has one set of saved numbers; the last save replaces the one before. The live scorebook now
notices when the numbers on the website changed since this phone last looked (it sends the "Saved At"
time it knows about; the server compares it with the sheet). If they differ, saving pauses and the
phone offers two buttons: **Use the saved numbers (drop my plays)** or **Replace them with what's on
this phone**. Nothing is overwritten until a person chooses. Phones also remember the numbers they
started the game from, so reloading the page no longer counts plays twice. Taking turns works: the
second phone loads after the first has saved and continues from those numbers. To undo this change,
revert the pull request; the sheet layout is unchanged.
