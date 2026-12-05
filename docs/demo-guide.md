# RosterIQ employer walkthrough

Record a three-to-five-minute walkthrough covering roster generation, different brand schedules, conflict detection, and a change to a saved roster. Open the [live RosterIQ demo](https://rosteriq-workforce.streamlit.app/) in a fresh browser session, or launch local demo mode using the [README](../README.md). Select **December 2026** and region **IN**. A fresh session has a synthetic staff catalogue and an empty saved roster.

## 0:00–1:00 · Dashboard, brand schedules, and optimization

1. Show the dashboard counts and the coverage area. Explain that staffing demand depends on each brand's operating calendar, qualified employees, and work limits.
2. Open **Working rules → Working calendars**. Compare UrbanVastra **Customer Support** (all seven days, open on public holidays) with LittleAnkur **Social Media** (all seven days, closed on public holidays) and RasoiCraft **Quality Assurance** (Monday–Friday, closed on public holidays). Point out that UrbanVastra **Email Support** has a different calendar from its Customer Support process.
3. Open **Roster planner** and select **Generate roster preview**. Review coverage and **Current staffing gaps**, then switch between Company and Brand views. **Feasible** means the solver found a solution. **Optimal** means it proved the objective could not be improved.
4. Leave the preview unsaved and use the controlled saved-roster change below. This keeps the example independent of which individual allocations CP-SAT selects.

## 1:00–3:10 · Saved allocation, approved leave, replacement

Use **December 5, 2026**, **RasoiCraft**, **Order Processing**, **Day** throughout. The minimum is one person. The original employee is **Meera Iyer** (`EMP013`, ID 13). Her backup is **Riya Fernandes** (`EMP015`, ID 15).

1. In **Roster planner**, select **Saved roster**. Expand **Add or edit a saved allocation** and leave **Allocation to edit** on **Add new allocation**. Set the employee to Meera, brand to RasoiCraft, shift to Day, date to December 5, and processes to Order Processing. Select **Review manual change**, check **I approve this exact change to the saved roster**, and select **Save validated change**.
2. In **Assignments**, expand **Add or edit assignment**. Create a new assignment for Riya, RasoiCraft, and Order Processing. Clear **Open-ended assignment**, set both effective dates to December 5, keep **Active assignment** checked, and select **Save assignment**.
3. In **Leave management → Leave requests**, expand **Create leave request**. Select Meera, set both dates to December 5, enter leave type `Personal` and reason `Demo coverage check`, and submit. Expand **Review pending leave**, select this exact request, choose **Approve**, and confirm.
4. In **Conflicts and validation**, set **Finding date** to December 5, **Finding brand** to RasoiCraft, and **Finding process** to Order Processing. Point out the approved-leave error and the one open position. Select **Find replacements**. The selected option should be Riya.
5. Review the removal and replacement, check **I approve applying the displayed replacement**, then select **Apply approved replacement**. The hard error should clear, and the filtered staffing warning should disappear. Other month-wide staffing warnings are expected in this controlled, sparsely staffed roster.

## 3:10–4:45 · Optional highlights and architecture

Prioritize the four required demonstrations above. If time allows, show one scenario or report highlight before the architecture summary.

1. In **Scenario Simulator → Staffing & calendar**, select RasoiCraft / Order Processing and set **Additional staff per operating day** to **1**. Select **Add rule change**, choose **5 seconds per solve**, and select **Run simulation**. Show how the retained roster and simulated result compare against changed demand. The staffing rule in the saved database stays intact.
2. In **Risk Radar**, show a risk whose evidence is a demand-to-capacity bound. In the cross-training tab, inspect **RasoiCraft / Order Processing** on **December 5, 2026**. If a potential trainee is shown, explain that the scenario shortcut evaluates a hypothetical qualification before any assignment is changed.
3. In **Workforce Analytics**, show workload, utilization, and fairness. This controlled roster has one saved employee-day. For a fuller report, return to the planner and generate a **new** preview after the repair, approve the additions, then return to analytics. A previous preview is stale once the roster changes.
4. Open **Excel report**, select **Prepare Excel report**, then **Download Excel report**. Mention that the planner separately exports filtered roster data to CSV.
5. Close with the architecture in one sentence. Streamlit runs the workflow, CP-SAT solves coverage, SQLite stores the working data, and the independent validator checks changes before they are saved.

For a repeatable run, open a fresh private browser session. Demo allocations, qualifications, and leave changes belong to the browser session that created them.
