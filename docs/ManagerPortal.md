# Manager Portal (draft) — how to set it up

Managers sign in at **/manager** with their **email address and manager code**,
then set the lineup for each upcoming game and print a score sheet.

## One-time setup (Tom, in the private control sheet)
The first time anyone opens `/manager`, the site creates a tab called
**Manager Access** with one row per team (Division, Team, Manager Name already
filled in from the Players tab). You add two things to each row:

| Column | What to put |
|---|---|
| Manager Email | the manager's email address |
| Manager Code | any word or number you choose for that manager, e.g. `aces42` |

A row with a blank email **or** a blank code can never sign in. Capital letters
and spaces don't matter. To lock a manager out, blank their code (takes about a
minute to apply). To start a new season, update the teams/schedule as usual;
add a row for any new team.

A second tab, **Lineups**, is created automatically. It holds one row per player
per game. Nothing needs to be typed there.

## What managers see
- Only their own team's upcoming (unplayed, not cancelled) games.
- Roster with Playing/Out, 11 field positions + Extra Hitter, batting order, subs
  from the other teams in the division.
- A **Print score sheet** button once a lineup is saved.

## Known limits of this first draft
- A saved lineup is tied to the game's date, time and teams as scheduled. If a
  game is moved to a new date/time, its lineup needs to be set again.
- Positions are defined in `lineups.py` (`POSITIONS`) if the list should change.
- Post-game stats entry and league leaders are the next steps (not built yet).

## Undo
Everything is new files plus one line in `app.py`. Reverting the pull request
removes the feature; the rest of the site is untouched.
