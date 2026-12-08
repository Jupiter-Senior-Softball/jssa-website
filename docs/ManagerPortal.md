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

## Where lineups are stored
A **Lineups** tab on the private control sheet is created automatically the
first time a lineup is saved. One row per player per game. Nothing to type there.

## Known limits of this first draft
- A saved lineup is tied to the game's date, time and teams as scheduled. If a
  game is moved to a new date/time, its lineup needs to be set again.
- Sign-in is a last name + team, so it is only as private as those two facts.
  It can see roster names and set lineups, nothing else (no emails, phone
  numbers, or admin pages). Eight wrong tries in a row from one device pauses
  sign-in for about 15 minutes.
- Positions are defined in `lineups.py` (`POSITIONS`) if the list should change.
- Post-game stats entry and league leaders are the next steps (not built yet).

## Undo
Everything is new files plus one line in `app.py` and a tiny addition in
`sheets.py` (each player's last name). Reverting the pull request removes the
feature; the rest of the site is untouched.
