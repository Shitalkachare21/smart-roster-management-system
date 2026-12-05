# Smart Roster Management System

A Django web application that helps an operations manager **plan, generate, validate, edit and publish monthly rosters**
across many brands, processes and pods. It solves the underlying scheduling problem (who must cover what, on which
days, under which rules) rather than digitising a spreadsheet. Built for the Datastraw tech internship assessment.

- **Live demo:** `<your deployed URL>`
- **Stack:** Python 3.10, Django 5.2, SQLite, HTML/CSS/JavaScript, Bootstrap 5
- **Reliability first:** a deterministic generator judged by an independent validator, with ~150 automated tests.

## What it does (mapped to the assignment)

| Assignment section | Where it lives |
|---|---|
| A. Team, brand and process management | Django Admin (`/admin/`): pods, employees, brands, processes, brand-processes, allocations. No code change needed to add or edit anything |
| B. Client-specific working rules | Per brand-process calendar (365 days / except public holidays / except Sundays and public holidays), minimum coverage, weekday and date overrides, shifts, dedicated-shift flag, fixed vs preferred weekly offs |
| C. Monthly roster generation | Dashboard (`/`) → Generate. Engine: `roster/engine/generator.py` |
| D. Conflict detection | `roster/engine/validator.py`; Issues page; every message explains the cause and suggests a fix. ERROR = mandatory, WARNING = preference |
| E. Views and editing | Company, pod, brand, process and employee views; click any cell to edit with a live impact preview |
| F. Handling changes | **Changes** page: leave or new coverage requirement → gaps flagged → verified fixes → apply |
| Optional extras done | Fair/staggered offs, preferences, backup recommendations, locked days, CSV export, publish workflow, audit trail, dynamic brands/pods/processes via Admin |

Also included: leave management (`/leaves/`), comp-off credits and redemptions (`/compoff/`), publish/unpublish with
automatic comp-off credit creation, four CSV exports, audit trail.

## Quick start (Windows, PowerShell or Command Prompt)

```
git clone <your repository URL>
cd roster_project
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
python manage.py migrate
python manage.py createsuperuser
python manage.py bootstrap_demo
python manage.py runserver
```

Open http://127.0.0.1:8000/ . On macOS/Linux use `source venv/bin/activate` and `cp .env.example .env`.

`bootstrap_demo` loads the sample data (15 brands, 31 employees, 3 pods) and generates draft rosters for December 2026
and January 2027. To reload the sample data from scratch use `python manage.py seed_data --reset` (this wipes master
data and rosters).

## Running the tests

```
python manage.py test roster
```

## Project layout

```
config/                     settings, root URLs
organization/               Pod, Employee, Brand, Process, BrandProcess, ProcessAllocation, Shift
rules/                      Holiday, CoverageOverride, CompOffRule
availability/               Leave, WeeklyOffRule, CompOffCredit, CompOffRedemption + leave/comp-off screens
roster/                     Roster, RosterEntry, RosterAssignment, Issue, AuditLog + views
roster/engine/             pure scheduling logic (no web code):
    demand.py              operating calendars and required coverage
    compoff.py             configurable comp-off eligibility and credits
    validator.py           every conflict check
    generator.py           weekly-off solver, assignments, backup fill
    editing.py             manual edits with impact preview
    resolver.py, changes.py  change impact analysis and verified fixes
    publishing.py, exports.py  publishing, comp-off credit creation, CSV
templates/, static/         Bootstrap UI
```

## Key assumptions (all configurable in the Admin unless noted)

1. Every employee gets **1 weekly off per Monday-Sunday week** (`weekly_offs_per_week` on the employee).
2. Maximum **6 consecutive working days** (`max_consecutive_days`).
3. A public holiday is off for an employee only when **none** of their primary or shared processes operate that day;
   otherwise they work it.
4. The operating calendar belongs to the brand-process; the schedule belongs to the employee. They are never mixed.
5. A working employee covers **all** their primary/shared processes that operate that day. Overlapping shifts are an
   error only when a process is marked `dedicated_shift`.
6. Backups (floaters, pod leads) are used only when **already working** that day. Pulling someone in from a weekly off is
   always a human decision.
7. Comp-off eligibility is **configured, never assumed**: employee flag, global rule per day type, brand-process override.
   Default: working a public holiday or a worked weekly off earns 1 credit (60 days validity); Sundays earn nothing.
8. One comp-off day uses one whole credit worth at least 1.0, earliest expiry first.
9. Weekly-off rules are checked on full Monday-Sunday weeks inside the month; consecutive days are counted inside the
   month (previous-month continuity is a known limitation).
10. Public holidays and all sample names are fictional and editable.

## Tell us how you think

### 1. How did you model employees, brands, processes, pods and their relationships?
Static facts and dated facts are kept apart. **Static:** `Pod` (with a lead), `Employee`, `Brand`, `Process`, and
`BrandProcess` (a process of a brand, which is the unit that needs coverage and carries the calendar type, minimum
staffing, default shift and a dedicated-shift flag). `ProcessAllocation` links an employee to a brand-process with a
role: `PRIMARY`, `SHARED` or `BACKUP`. **Rules:** `Holiday`, `CoverageOverride` (different minimum on a weekday or date),
`CompOffRule`. **Availability:** `WeeklyOffRule` (fixed = mandatory, otherwise a preference), `Leave`, and comp-off split
into `CompOffCredit` (earned) and `CompOffRedemption` (taken). **Dated:** `RosterEntry` says whether a person works,
is off, on leave or on comp-off; `RosterAssignment` says which brand-process and shift they cover that day. Coverage is
always counted from assignments, which is what makes multi-brand and multi-process employees, backups and shifts work.

### 2. How does your system generate a roster and decide it satisfies the constraints?
The generator makes four passes: (1) lock what is decided (approved leave, comp-off, holidays where nothing operates,
fixed weekly offs); (2) choose weekly-off days per employee, most constrained first, using a small dynamic program that
finds the lowest-penalty set of off days: mandatory rules carry huge penalties, preferences tiny ones, and coverage
slack is updated after every person so colleagues get staggered offs; (3) assign each working employee to their
operating processes; (4) fill remaining gaps with backups who are already working. A **separate validator** then judges
the result, so the generator is never graded by its own logic. It reports ERROR (mandatory), WARNING (preference) and
INFO, each with an explanation and a suggested fix. The same validator runs after generation, after every manual edit
and before publishing.

### 3. How did you handle single-resource brands versus brands with multiple employees?
There is no special case. A single-employee brand is one `PRIMARY` allocation covering every brand-process of the brand;
a multi-employee brand splits processes between people, shares a process between several (with a minimum coverage such
as 2 of 3), or overlaps assignments. The generator orders people by how critical they are (the inverse of how many
people share each of their processes), so sole resources are planned first. A sole resource on a 365-day process cannot
take a weekly off without a gap, so those gaps are expected and are covered by backups or flagged. Multi-person teams
have offs staggered automatically.

### 4. What happens when an employee who manages all processes for a brand is unavailable on a required day?
The coverage check reports, for each affected brand-process and day, how many people are assigned versus required,
names who is off and why, and lists options. The generator fills the gap with an allocated backup who is already working
(respecting a three-brand-per-day limit and dedicated-shift overlaps). If a leave is added after generation, the
**Changes** page shows every new gap before anything is saved and offers fixes that were each tested against the full
validator (a ready backup, or moving a flexible weekly off). Options that need a person's agreement, such as asking a
backup to work a weekly off, appear as advice including the comp-off they would earn. A gap with no safe fix stays
flagged as an error with that explanation.

### 5. How does the system handle conflicting requirements or insufficient staffing?
Mandatory rules and preferences are separated: a required coverage day beats a preferred weekly off, because the
preference costs far less than a coverage gap in the solver. When two mandatory rules collide (for example a fixed
Sunday off on a 365-day process) both are reported rather than one silently winning. Nothing is hidden: unresolved gaps
stay as errors with the cause and a suggestion, the dashboard shows the percentage of required days covered, and
publishing is blocked while errors exist unless the manager explicitly accepts them.

### 6. What did you automate and what is left under human control, and why?
Automated: weekly-off placement, assignments, backup fill, validation, impact analysis, fix verification, comp-off
credit projection and creation at publish, CSV export. Human: approving leave, applying a suggested fix, asking a backup
to give up a weekly off, approving a comp-off day, locking days, publishing with errors, and publishing itself. Those
decisions affect people, pay and goodwill, and depend on context the system does not have, so the system proposes and
proves, and the manager decides. Every manual action is recorded in the audit trail.

### 7. If the company doubled its team and brand count, what would you change?
The solver already works per employee and scales roughly linearly, and the validator is a single pass over the month, so
volume itself is fine. I would (a) move from SQLite to PostgreSQL; (b) index allocations by brand-process and employee
instead of scanning lists, and cache the loaded planning data; (c) generate pod by pod in a background task (Celery)
rather than in a web request; (d) replace the sequential heuristic with a constraint solver (OR-Tools CP-SAT) for
globally optimal rosters across pods, keeping the current validator as the judge; (e) add authentication with roles
(pod lead, operations manager) and per-pod permissions; and (f) paginate the grids.

### 8. If you had one more week, what would you improve first?
First, **continuity across months**: carry the previous month's last days and weekly-off history into the next roster so
consecutive-day rules and fairness hold across month boundaries. Then: pod-lead approval workflow with notifications
when a published roster changes, side-by-side comparison of alternative rosters, shift-level (hourly) coverage, and
drag-and-drop editing.

## Deployment

### PythonAnywhere (free, persistent SQLite)
1. Create a free account, open a **Bash console**, then:
   ```
   git clone <your repository URL> roster_project
   cd roster_project
   mkvirtualenv --python=/usr/bin/python3.10 roster
   pip install -r requirements.txt
   cp .env.example .env
   nano .env          # set DJANGO_SECRET_KEY, DJANGO_DEBUG=0, DJANGO_ALLOWED_HOSTS=<you>.pythonanywhere.com,
                      # DJANGO_CSRF_TRUSTED_ORIGINS=https://<you>.pythonanywhere.com, DJANGO_HTTPS=1,
                      # DJANGO_SUPERUSER_USERNAME / DJANGO_SUPERUSER_PASSWORD
   python manage.py migrate
   python manage.py bootstrap_demo
   python manage.py collectstatic --noinput
   ```
2. **Web** tab → *Add a new web app* → *Manual configuration* → Python 3.10.
3. Virtualenv: `/home/<you>/.virtualenvs/roster`. Source code: `/home/<you>/roster_project`.
4. Open the WSGI configuration file, replace its contents with:
   ```python
   import os
   import sys

   path = "/home/<you>/roster_project"
   if path not in sys.path:
       sys.path.insert(0, path)
   os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"

   from django.core.wsgi import get_wsgi_application
   application = get_wsgi_application()
   ```
5. Static files: URL `/static/` → directory `/home/<you>/roster_project/staticfiles`.
6. Press **Reload**. The site is at `https://<you>.pythonanywhere.com`.

### Render (alternative)
Create a *Web Service* from the GitHub repository. Build command: `bash build.sh`. Start command:
`gunicorn config.wsgi:application`. Set the environment variables from `.env.example`. Note: Render's free disk is
ephemeral, so changes reset on restart; `bootstrap_demo` in `build.sh` recreates the demo data.

## Known limitations
- No login screen for the planning pages (the Admin is login-protected). Add Django authentication before real use.
- Month boundaries are planned independently (see assumption 9).
- The solver is a deterministic heuristic, not a global optimiser.