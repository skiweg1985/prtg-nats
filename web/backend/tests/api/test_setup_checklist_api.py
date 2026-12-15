"""The dashboard carries the first-setup checklist, for every role."""

from __future__ import annotations

import pytest
from httpx import AsyncClient

from app.core.permissions import RoleName
from tests.api.test_probe_access_key import sign_in


@pytest.mark.parametrize("role", [RoleName.VIEWER, RoleName.ADMINISTRATOR])
async def test_the_dashboard_answers_with_the_checklist(
    client: AsyncClient, role: RoleName
) -> None:
    await sign_in(client, role)

    response = await client.get("/api/v1/dashboard")

    assert response.status_code == 200, response.text
    setup = response.json()["setup"]
    assert setup["completed_at"] is None
    steps = {step["key"]: step for step in setup["steps"]}
    assert list(steps) == [
        "sign_in",
        "stack",
        "prtg_core",
        "probe_enrolled",
        "probe_connected",
        "first_sensor",
    ]
    assert steps["sign_in"]["state"] == "done"
    assert steps["probe_connected"]["state"] == "open"
    assert steps["first_sensor"]["optional"] is True
