# RosterIQ technical approach

RosterIQ models a monthly workforce plan as demand by brand, process, date, and shift. The planner must satisfy employee eligibility and availability even when meeting all demand is impossible. Managers need to see the remaining gaps and review later changes before they affect a saved roster.

## Architecture and data model

Streamlit manages input, views, and session state. SQLAlchemy defines relationships and transactions over SQLite. Modules under `engine/` handle search, validation, repairs, analytics, simulations, and Excel reporting. The UI calls those modules and keeps approval controls near the actions they authorize.

Pods group employees and can have a lead. Time-bounded assignments connect employees to brands and processes. Working rules define operating weekdays, shift, regional holiday behavior, and minimum staff. Leave requests and used compensatory credits block availability. An employee-day roster entry points to a brand and shift, and child rows record process coverage. This lets one shift count for several qualified processes without double-booking the employee.

Managers add pods directly in the catalogue and can assign an active employee from that pod as its lead. Assignment deactivation preserves the row and removes its eligibility. The demo seeds 30 fictional employees, 25 fictional brands, and five pods, with 20 single-resource brands and five multi-resource brands. The seed includes separate and shared processes, several operating calendars, regional holidays, and employee-specific weekly-off preferences.

## Optimization and validation

The optimizer creates decisions for eligible employee/date/brand/shift combinations and tracks shortage variables for individual staffing requirements. Hard constraints enforce active and effective qualifications, date availability, calendars, shifts, one allocation per employee-day, weekly caps, and consecutive-day limits. Fixed neighboring roster entries participate in boundary checks. The objective gives uncovered staffing positions priority over weekly-off preferences and workload balance. A feasible result is usable subject to validation and approval, while an optimal result carries a solver proof for its objective. An unknown result offers no plan to save.

The independent validator checks submitted or saved allocations against current data and reports hard errors, staffing warnings, and preference information. It distinguishes an invalid allocation from an uncovered position. When leave or compensatory time invalidates a shift, the resolver considers adding a qualified employee, extending same-shift process coverage, or reassigning an employee on the same day. It rejects a proposal that introduces a hard error or worsens another shortage.

## Approval and decision support

Roster generation creates a preview. Approval and persistence are separate. Manual edits show staffing impact, and replacements show the allocations they remove or add. Save paths recheck the current roster and staffing impact in transactions. Public demo sessions each receive an independent in-memory database seeded with fictional data.

Scenario simulation compares equivalent baseline and changed solves using disposable copies. The retained plan is also evaluated under changed demand so a manager can see the value of replanning. Risk Radar separates proven capacity shortfalls from rule-based indicators. Cross-training suggestions can be tested in the simulator before qualifications change. Utilization divides scheduled days by an optimistic capacity bound, and the fairness scorecard exposes several workload and preference measures. CSV and Excel exports support independent review.

## Verification and scalability

Pytest covers schema and seed integrity, solver and validator rules, month boundaries, replacement eligibility, stale approvals, roster editing, reports, and demo isolation. Streamlit AppTest exercises page rendering and operational workflows. The project uses a small configurable solver worker count and time budgets to manage interactive latency.

SQLite is appropriate for assessment-scale data and trusted local use. A shared deployment would need authorization, an authenticated audit trail, durable storage, and monitoring. At higher volumes, measure model size and solve times by planning horizon before deciding whether to queue jobs, partition demand, or introduce broader multi-employee repairs. Cross-training indicators are decision support and depend on the recorded skills and current roster.

The scheduler constructs effective demand once. The working calendar and regional holiday policy determine whether a process operates. For operating dates the minimum comes from the specific-date override, weekday override, or recurring default in that order. The validator, replacement resolver, scenario comparisons, analytics, risk calculations, and reports consume this dated demand. Approval compares the reviewed requirements with current effective demand. The additive override table is installed automatically in demo sessions and requires an explicit migration on existing workspaces.

The planner provides separate filters for an employee's home pod and the brand's operational pod. The home-pod calendar includes cross-pod assignments and shows the lead. Regional holidays are shown in calendar headers independently of work, leave, compensatory leave, preferred offs, or unallocated days. Brand and process views expose daily required, covered, and uncovered positions, including in CSV. The Excel staffing sheet reports the same daily values.

Schedule changes, including later approved absences, surface findings on review. Approved leave cancellation remains out of scope because the current schema has no distinct cancellation state or record of the original decision after a status change. Automated roster-change notifications are outside the current workflow.
