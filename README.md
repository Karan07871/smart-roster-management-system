# RosterIQ

**Intelligent Workforce Planning**

Plan smarter. Allocate better. Operate seamlessly.

RosterIQ plans monthly staffing with OR-Tools CP-SAT, validates saved and proposed rosters, and recommends targeted replacements for uncovered work. It was built independently for the DATASTRAW technical internship assessment.

Operations teams must match qualified people to brand-specific calendars and shifts while handling leave, holidays, work limits, and staffing shortages. RosterIQ makes the tradeoffs visible before a manager approves a roster or replacement.

**[Open the live RosterIQ application](https://rosteriq-workforce.streamlit.app/)** · Isolated demo with synthetic data

[Employer demo guide](docs/demo-guide.md) · [Technical approach](docs/technical-approach.md)

## Application preview

![Workforce Analytics page in the seeded RosterIQ demo](docs/screenshots/workforce-analytics.png)

[Risk Radar screenshot](docs/screenshots/risk-radar.png) · [Scenario Simulator screenshot](docs/screenshots/scenario-simulator.png)

## Architecture

Python 3.13, Streamlit, SQLAlchemy, SQLite, Google OR-Tools CP-SAT, pandas, Plotly, openpyxl, and pytest.

```mermaid
flowchart LR
    UI["Streamlit · 11 pages"] --> Services["UI service and approval layer"]
    Services --> Engine["CP-SAT scheduler · validator · resolver"]
    Services --> Intel["Scenario simulator · risk · workforce analytics"]
    Intel --> Engine
    Intel --> Copy["Disposable SQLite scenario copy"]
    Engine --> Data["SQLAlchemy models and sessions"]
    Services --> Data
    Data --> Store["Isolated demo DB or local workspace DB"]
    Intel --> Excel["Seven-sheet Excel workbook"]
```

```mermaid
erDiagram
    PODS ||--o{ EMPLOYEES : contains
    EMPLOYEES o|--o{ PODS : leads
    EMPLOYEES ||--o{ EMPLOYEE_ASSIGNMENTS : holds
    BRANDS ||--o{ EMPLOYEE_ASSIGNMENTS : qualifies
    PROCESSES ||--o{ EMPLOYEE_ASSIGNMENTS : qualifies
    BRANDS ||--o{ BRAND_PROCESS_RULES : defines
    PROCESSES ||--o{ BRAND_PROCESS_RULES : defines
    BRAND_PROCESS_RULES ||--o{ STAFFING_OVERRIDES : has
    EMPLOYEES ||--o{ LEAVE_REQUESTS : requests
    EMPLOYEES ||--o{ COMP_OFFS : earns
    COMP_OFFS ||--o| COMP_OFF_USES : redeemed_as
    EMPLOYEES ||--o{ WEEKLY_OFF_PREFERENCES : specifies
    EMPLOYEES ||--o{ ROSTER_ENTRIES : works
    BRANDS ||--o{ ROSTER_ENTRIES : receives
    ROSTER_ENTRIES ||--o{ ROSTER_ENTRY_PROCESSES : covers
    PROCESSES ||--o{ ROSTER_ENTRY_PROCESSES : covered_by
    HOLIDAYS {
        date holiday_date
        string region
    }
```

Holidays are standalone records matched by region and date. Each applicable brand–process rule determines whether work continues on holidays.

### Configure minimum staffing

Set the recurring default under **Working Rules → Working calendars**. Open **Staffing overrides** to set or remove a minimum for one weekday or one calendar date. The system first checks whether the working calendar and regional holiday policy permit work. On an operating date, a specific-date minimum wins over a weekday minimum, which wins over the recurring default. An override never opens a closed date.

For example, configure a default of two for a Monday–Saturday process, a Saturday override of three, and a December 25 override of four. The Christmas minimum is four only if the process operates on that weekday and the regional holiday policy permits it. Coverage dashboards, the solver, validation, replacements, and reports use the same effective requirement. A staffing change invalidates a reviewed preview when its effective demand changes.

## Run a disposable demo

Use Python 3.13. From the repository root in PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
$env:SMARTROSTER_MODE = 'demo'
$env:ROSTER_SOLVER_WORKERS = '2'
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1
```

Open the local URL printed by Streamlit. The demo starts in December 2026 with 30 fictional Indian employees using reserved `example.com` email addresses, five operations pods, and 25 fictional brands inspired by India's D2C market. The brand names do not represent DATASTRAW clients. Each Streamlit session gets its own in-memory SQLite database. Changes survive reruns within that session and are discarded when the session ends. Demo mode ignores workspace database settings.

On Linux or macOS, use the corresponding virtual-environment executable.

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
SMARTROSTER_MODE=demo ROSTER_SOLVER_WORKERS=2 .venv/bin/python -m streamlit run app.py --server.address 127.0.0.1
```

### Review workflow

1. Open **Roster Planner**, set the period to December 2026 and region to IN, then generate a preview. Review coverage, the calendar matrix and shortage reasons. Confirm approval before saving.
2. Switch to **Saved roster** to test an individual allocation edit. The editor validates the proposed change and shows any staffing impact for review. The **Employee home pod** view includes work across brand pods and shows the home pod lead. **Brand operational pod** groups work by the brand. Calendar headers mark public holidays alongside each employee's actual allocation status. Brand and process views include a daily staffing table and CSV export. Both pod labels are included in roster exports.
3. Follow the [controlled leave repair](docs/demo-guide.md) to demonstrate a replacement in a fresh synthetic session.
4. Under **Leave Management → Earned comp-off**, record an approved credit's actual leave date. This blocks scheduling on the date taken and flags any conflicting saved allocation.

The December sample has staffing shortages by design. Some processes have a single qualified employee and more operating days than that employee may work. CP-SAT minimizes uncovered staff positions first, then optimizes a weighted combination of preferences and workload. One employee-day allocation can cover multiple qualified processes in the same brand and shift.

## Workforce Intelligence

**Scenario Simulator** lets a manager stack employee absences, higher staffing minimums, added operating weekdays, and month-long qualifications. A staffing increase applies to the effective minimum, including on overridden dates. It copies the workspace into disposable SQLite memory and reoptimizes both the baseline and scenario using the same engine and time limit. Both solves clear the selected month in the copy and honor saved commitments in adjacent months. The retained-plan view checks the saved roster against the changed assumptions, or uses the baseline solve if no saved roster exists. It counts coverage using the validator's eligible process assignments and reports work-limit conflicts separately. A feasible solve is an incumbent with no proof of optimality. An unknown solve has no coverage figures.

**Risk Radar** ranks four levels. Critical means daily eligible headcount or an optimistic weekly capacity bound is below demand. The weekly bound sums, per employee, the smaller of eligible requirement dates and the weekly work limit. It ignores competing work and streak limits, so exceeding even this bound proves a shortfall for the requirement. High indicates single-person dependence, an upcoming absence with insufficient qualified cover, or a saved shortage on three or more dates in the selected month. Moderate indicates competing effective qualifications or an upcoming absence with enough eligible staff. Low flags saved assignments at or within one workday of a work limit. These indicators carry evidence and actions rather than probability estimates.

The cross-training tab ranks currently qualified candidates first, then considers other effective qualifications for the same process, pod membership, and saved workload. It checks leave, competing allocations, and work limits on the selected date. Potential trainees require training and authorization. The scenario shortcut queues a hypothetical qualification so managers can measure the impact without changing assignments. A candidate can cover at most one open staff position for a requirement on that date, and broader replacement feasibility still needs review.

**Workforce Analytics** reports saved employee-days, staffing coverage by brand and process, and employee utilization. The utilization denominator is an upper bound. For each Monday–Sunday week, take the smaller of (1) active in-month days excluding approved leave and approved comp-off and (2) the weekly work limit minus fixed outside-month commitments in the same week. Sum those weekly values. A zero denominator gives an undefined utilization rate. The remaining theoretical capacity is the nonnegative difference between this bound and saved workdays. Specific work can still be blocked by qualifications, shifts, competing allocations, or consecutive-day limits.

Fairness metrics show weekends, Sundays, regional holidays, preference outcomes, streak length within the month, and utilization relative to the employee's capacity. A preferred weekday with no saved allocation counts as honored. There is no aggregate fairness score. Coverage explanations report verified checks against the saved plan and do not infer why the optimizer selected an employee.

The downloadable Excel workbook captures a saved-month snapshot with seven formatted sheets, literal text handling, and a generation timestamp in India Standard Time. Existing CSV downloads remain available in the planner. Intelligence features add no schema migration. Change history remains outside this module.

The workbook includes **Executive Summary**, **Monthly Roster**, **Staffing Shortages**, **Employee Utilization**, **Fairness Metrics**, **Brand Risk Analysis**, and **Recommended Actions**.

## Use an existing workspace database

Set `SMARTROSTER_MODE=workspace` and optionally set `ROSTER_DATABASE_URL` to an SQLite URL. In the default `auto` mode, an existing local `roster.db` or an explicit database URL selects workspace mode. A clean checkout with neither opens the disposable demo. The app never seeds an existing workspace automatically.

An older workspace database can still open and show earned comp-off credits. Recording usage requires one additive table, `comp_off_uses`, keyed by the approved earned credit and containing the actual date taken. The migration preserves existing rows and can be run repeatedly. After explicit authorization and a verified SQLite backup, run:

```powershell
Remove-Item Env:SMARTROSTER_MODE -ErrorAction SilentlyContinue
.\.venv\Scripts\python.exe -m data.migrate_comp_off --confirm-backed-up
```

The migration targets the configured `ROSTER_DATABASE_URL` or the repository's `roster.db`. Confirm that URL and keep the backup before running it.

Staffing overrides use a separate additive `staffing_overrides` table. Older workspaces retain recurring-default behavior until migration. After explicit authorization and a verified backup of the intended database, run:

```powershell
.\.venv\Scripts\python.exe -m data.migrate_staffing_overrides --confirm-backed-up
```

The migration can be repeated and changes no existing rows. Fresh disposable demo sessions install the table automatically.

## Verify

For an existing synthetic workspace, preview the employee, brand, and pod name updates with:

```powershell
.\.venv\Scripts\python.exe -m data.update_employee_names --database .\roster.db
```

The preview shows old and new values. After approval, append `--apply` to create a fresh SQLite backup and make the updates in one transaction. The utility keys employees by code and checks known legacy or current brand and pod names against their existing IDs. Assignments, leave, and saved rosters stay intact. Pass `--employees-only` if only the earlier employee update is needed. Use this utility for legacy workspaces to avoid reseeding.

### Automated checks

```powershell
.\.venv\Scripts\python.exe -m pip check
New-Item -ItemType Directory -Force -Path .pytest_cache | Out-Null
.\.venv\Scripts\python.exe -B -m pytest -q --basetemp=.pytest_cache/verify
```

Tests use temporary SQLite databases. The application does not load `.env` files directly. Set the values in the shell or hosting environment, using `.env.example` as a reference.

## Streamlit Community Cloud

After publishing the approved source to GitHub, use these [Community Cloud deployment settings](https://docs.streamlit.io/deploy/streamlit-community-cloud/deploy-your-app/deploy).

| Setting | Value |
|---|---|
| Repository | `Karan07871/smart-roster-management-system` |
| Branch | `main` |
| Main file path | `app.py` |
| Python version | `3.13` in Advanced settings |
| App URL | Choose an available RosterIQ subdomain |
| Secrets | Use the following non-sensitive configuration |

```toml
SMARTROSTER_MODE = "demo"
ROSTER_SOLVER_WORKERS = "2"
```

| Environment variable | Purpose |
|---|---|
| `SMARTROSTER_MODE` | Use `demo` for isolated synthetic sessions, `workspace` for local persistent data, or `auto` to infer mode. |
| `ROSTER_SOLVER_WORKERS` | Positive CP-SAT worker count. The default is two. |
| `ROSTER_DATABASE_URL` | Optional SQLite URL for workspace mode. Leave unset on the public demo. |

The public demo seeds synthetic data in memory and isolates changes by Streamlit session. Workspace administration is intended for a trusted local environment. Keep databases, backups, exports, and credentials outside the submitted repository.

## Assessment reasoning

### Q1. How did you model employees, brands, processes, pods, and their relationships?

Employees belong to pods, which can have a lead. Effective-dated assignments link employees to brand–process pairs. Separate rules define demand and calendars. A saved roster entry represents one employee-day, brand, and shift, with child links for the processes covered.

### Q2. How does your system generate a roster and determine whether it satisfies the required constraints?

CP-SAT chooses eligible allocations from the brand–process calendars, shifts, holiday rules, and approved absences. It enforces one allocation per employee per day and weekly and consecutive-day limits, including relevant adjacent-month commitments. A separate validator checks the result and reports hard errors, staffing gaps, and preference violations. Feasible and optimal results are labeled separately.

### Q3. How did you handle the difference between single-resource brands and brands with multiple employees?

The catalogue classifies brands by distinct employees in assignment history. The scheduler checks active, effective qualifications for each date. A single qualified employee can cover several processes on one brand and shift. With multiple employees, the solver can distribute work by qualification and meet headcount above one when capacity allows.

### Q4. What happens when an employee manages all processes for a brand but is unavailable on a required working day?

Their approved absence makes them ineligible. The validator flags each uncovered requirement. The resolver can propose a qualified substitute who covers multiple compatible processes without creating another shortage. With no valid substitute, the gaps remain visible for a manager to address.

### Q5. How does your system handle conflicting requirements or insufficient staffing?

Hard eligibility and work limits stay in force. The objective minimizes uncovered positions before weekly-off preferences and workload balance. Shortage reporting distinguishes proven limits from possible causes. If fixed roster conflicts make the model infeasible, the application reports that status and offers no preview to save.

### Q6. Which parts of the process did you automate, and which did you leave under human control? Why?

The system generates previews, validates coverage, and recommends replacements. Managers control assignments, leave decisions, roster saves, and repairs. Saving these decisions requires review because changing a shift can affect both employees and other staffing requirements.

### Q7. If the company doubled its team and brand count, what would you change about your solution?

I would benchmark representative months first. For shared use, I would move persistence to a server database, add authenticated approvals, and run longer solves as background jobs. I would partition demand only where employees and qualifications do not cross those boundaries.

### Q8. If you had one additional week to work on this, what would you improve first?

I would prioritize correcting or cancelling approved leave with a recorded reason and a fresh impact review. Changes should preserve the original decision for audit and revalidate affected rosters without rescheduling anyone automatically.

## Limitations and future work

- The replacement resolver searches within one date for a single replacement employee. Multi-day or multi-employee chains require a broader solve.
- A brand–process rule has one named shift. Staffing overrides change headcount for that shift on operating dates.
- Assignment removal is deactivation. Inactive records remain visible, and deactivation can invalidate existing allocations when revalidated. Review pending leave supports approval or rejection. An already approved leave request has no edit or reversal action in the UI.
- SQLite workspace mode has no authentication or durable actor audit trail. A multi-user deployment would need identity, permissions, an audit log, and a server database.
- The model operates at day and named-shift granularity. It does not handle intra-shift scheduling.
- Demo state is disposable. For larger deployments, benchmark representative demand and concurrent sessions, then consider a background solver queue and persistent planning snapshots.
