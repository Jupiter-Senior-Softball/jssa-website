# Manager Portal (draft) — how it works

Managers sign in at **/manager** with their **team** and **last name**, then set
the lineup for each upcoming game and print a score sheet.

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
- Division league leaders and the player opt-out are the next step (not built yet).
- Stats are tied to the game the same way lineups are, so a moved game needs its stats re-entered.

## Undo
Everything is new files plus one line in `app.py` and a tiny addition in
`sheets.py` (each player's last name). Reverting the pull request removes the
feature; the rest of the site is untouched.
