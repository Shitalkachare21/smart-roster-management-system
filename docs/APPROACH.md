# Approach note

**Short version (for the submission email):** I modelled the problem as static allocations (who is eligible for which
brand-process, as primary, shared or backup) versus dated roster entries and assignments, so single-employee brands,
shared processes and multi-brand backups all use the same data. A deterministic generator places weekly offs with a
penalty-based solver and fills gaps with backups who are already working, and an independent validator separates
mandatory errors from preference warnings and explains every conflict. After generation, a Changes page analyses a leave
or new coverage requirement before saving, proposes fixes that were each verified against the full rule set, and leaves
publishing, comp-off approval and any people-affecting decision to the manager.

## Architecture
Django apps hold the data and screens; all scheduling logic lives in `roster/engine/`, plain Python with no web code,
so it is unit-testable (~150 tests). The pipeline is:

`master data → demand (which processes operate, how many people) → generator → validator → views → manual edit /
change analysis → validator again → publish → comp-off credits → CSV`.

## Key decisions and trade-offs
1. **Two layers per day.** `RosterEntry` (attendance) and `RosterAssignment` (work, shift, source). One status per
   person per day cannot describe someone covering three brands or a backup; assignments can.
2. **Generator and validator are separate.** The generator optimises; the validator judges. A bug in one cannot hide
   in the other, and the same validator guards manual edits, changes and publishing.
3. **Penalties instead of hard-coded rules.** Mandatory rules get huge penalties and preferences small ones, so
   priorities are explicit and tunable. A dynamic program per employee finds the cheapest valid off-day pattern.
4. **Never silently invalid.** Gaps that cannot be filled remain errors with a cause and a suggestion.
5. **Verified suggestions only.** A fix is shown only if applying it to a copy of the roster introduces no new mandatory
   error. Suggestions that need a person's consent are advice, not buttons.
6. **Comp-off is configuration.** Earned credits and taken days are separate tables; eligibility comes from employee,
   global and brand-process rules, so nothing assumes that every holiday worked earns a day.
7. **Human in the loop where it matters.** Leave approval, fixes, comp-off approval and publishing are manager actions
   with an audit trail.

## Known limitations and next steps
Month boundaries are planned independently; the solver is heuristic rather than globally optimal; planning pages have no
login. With more time: cross-month continuity, role-based approval with notifications, a CP-SAT solver for global
optimality, shift-level coverage, and comparison of alternative rosters.