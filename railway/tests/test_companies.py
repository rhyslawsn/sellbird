"""The agent can save and update companies (patch_tools.py)."""

import pytest

from tests.test_mcp_server import _call, _server, core  # noqa: F401


@pytest.mark.asyncio
async def test_add_is_matched_on_domain_and_update_changes_only_what_is_given(core):
    server = _server(core[0])
    first = await _call(server, "company_add", {"name": "Example Co", "website": "https://www.example.com/",
                                                "location": "Springfield"})
    assert first["created"], first
    again = await _call(server, "company_add", {"name": "Other", "website": "example.com"})
    assert again["company_id"] == first["company_id"] and not again["created"]
    out = await _call(server, "company_update", {"company_id": first["company_id"], "industry": "Testing"})
    assert out["changed"] == ["industry"], out
    [row] = (await _call(server, "companies_list"))["result"]
    assert (row["name"], row["domain"], row["location"], row["industry"]) == (
        "Example Co", "example.com", "Springfield", "Testing")


@pytest.mark.asyncio
async def test_bad_input_is_refused(core):
    server = _server(core[0])
    a = await _call(server, "company_add", {"name": "A", "website": "a.example.com"})
    await _call(server, "company_add", {"name": "B", "website": "b.example.com"})
    for args in ({"website": "b.example.com"}, {"website": "not a site"}, {}):
        out = await _call(server, "company_update", {"company_id": a["company_id"], **args})
        assert not out.get("success"), out
    assert not (await _call(server, "company_update", {"company_id": "nope", "name": "x"})).get("success")
