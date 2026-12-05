from datetime import date

from sqlalchemy import select

from database import LeaveRequest, RosterEntry
from engine.scenarios import DemandChange, Qualification, Scenario, Unavailability, run_scenario
from test_scheduler import employee, qualify, rule, session


def test_combined_scenario_preserves_saved_source(session):
    first, backup = employee(session), employee(session, "B")
    need = rule(session)
    begin = date(2026, 12, 7)
    qualify(session, first, need, end=None)
    from database import RosterEntryProcess
    session.add(RosterEntry(employee_id=first.id, brand_id=need.brand_id, shift_name="Day",
                            roster_date=begin, processes=[RosterEntryProcess(process_id=need.process_id)]))
    session.commit()
    result = run_scenario(session.bind, 2026, 12, "IN", Scenario(
        (Unavailability(first.id, begin, begin),),
        (DemandChange(need.brand_id, need.process_id, 1, (1,)),),
        (Qualification(backup.id, need.brand_id, need.process_id),),
    ), time_limit=4)
    assert result.saved.covered == 1
    assert result.retained.hard_errors == 1 and result.retained.covered == 0
    assert result.simulated.required > result.baseline.required
    assert result.simulated.hard_errors == 0
    assert any(row.employee_id == backup.id and row.day == begin for row in result.simulated.allocations)
    assert session.scalar(select(LeaveRequest)) is None
    assert session.scalar(select(RosterEntry)).employee_id == first.id
    session.refresh(need)
    assert need.working_days == [0] and need.minimum_staff == 1
