from urllib.parse import parse_qs

import httpx
import pytest

from app.config import Settings
from app.ranking import GREECE_BASED, geography
from app.registry import registry_specs
from collectors import http as safe_http
from collectors.http import ISG_SEARCH, CollectionError, PublicHTTP
from collectors.isg import greece_selection, search_results
from collectors.registry import ADAPTERS

FORM = """
<form name="formSearchCriteria" method="post" action="/jobs/search/index.jsf?dswid=-123">
 <input type="hidden" name="javax.faces.ClientWindow" value="-123">
 <input type="hidden" name="javax.faces.ViewState" value="public-view">
 <input type="hidden" name="unreviewed" value="ignore">
 <div class="dienstort-tree" id="formSearchCriteria:j_idt73">
  <li class="ui-treenode-leaf" data-rowkey="1_1">Italy</li>
  <li class="ui-treenode-leaf" data-rowkey="2_3">Greece</li>
 </div>
</form>
"""
CARD = """
<tr data-ri="0"><td><div class="description">
 <a href="/jobs/ad/Director-123?dswid=-123"><h5>Director</h5></a>
 <div class="place"><small>Greece</small></div>
 <div class="col-lg-3"><small>Dec 4, 2026</small></div>
</div></td></tr>
"""


def results(rows, total):
    return f"""<partial-response><changes>
    <update id="formSearchCriteria:resultcount"><![CDATA[{total} Search Results]]></update>
    <update id="stellenangebote"><![CDATA[<table>
    <tbody id="stellenangebote:inseratDataTable_data">{rows}</tbody>
    </table>]]></update></changes></partial-response>""".encode()


@pytest.fixture(scope="module")
def spec():
    source = next(s for s in registry_specs()[0] if s.source_id == "seed-isg-greece")
    return source.model_copy(update={"rate_limit": 1000})


async def test_location_filter_uses_only_reviewed_form_over_https(spec, monkeypatch):
    async def address(host, port):
        assert (host, port) == ("www.isg.com", 443)
        return "8.8.8.8"

    monkeypatch.setattr(safe_http, "public_address", address)
    calls = []

    def respond(request):
        calls.append(request.method)
        assert request.url.scheme == "https"
        assert request.headers["host"] == "www.isg.com"
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        assert request.url.path == "/jobs/search/index.jsf"
        if not request.url.query:
            url = ISG_SEARCH.replace("https:", "http:") + "?dswid=-123"
            return httpx.Response(302, headers={"Location": url})
        if request.method == "GET":
            return httpx.Response(200, text=FORM)
        fields = parse_qs(request.content.decode())
        assert fields["formSearchCriteria:j_idt73_selection"] == ["2_3"]
        assert fields["javax.faces.partial.event"] == ["select"]
        assert "unreviewed" not in fields
        other = CARD.replace("123?", "124?").replace("Greece", "Greece, Austria")
        return httpx.Response(200, content=results(CARD + other, 2))

    async with PublicHTTP(Settings(), transport=httpx.MockTransport(respond)) as client:
        data = await ADAPTERS[spec.adapter].collect(client, spec)
    assert calls == ["GET", "GET", "GET", "POST"]
    local, international = data.postings
    assert geography(local)[0] == GREECE_BASED
    assert geography(international)[0] != GREECE_BASED
    assert local.url == "https://www.isg.com/jobs/ad/Director-123?displayISGJob=1"
    assert "-123" not in str(local.evidence)


async def test_isg_permission_and_destination_fail_closed(spec):
    async with PublicHTTP(Settings()) as client:
        for location in (
            "http://www.isg.com/jobs/search/index.jsf?dswid=12&action=save",
            "http://www.isg.com/jobs/apply?dswid=12",
            "http://example.org/jobs/search/index.jsf?dswid=12",
        ):
            with pytest.raises(CollectionError):
                client._redirect(
                    httpx.Response(
                        302, headers={"Location": location}, request=httpx.Request("GET", ISG_SEARCH)
                    ),
                    spec,
                )
        for field in ({"source_id": "other"}, {"access_policy": "restricted"}, {"allowed_hosts": []}):
            with pytest.raises(CollectionError):
                await client.isg_greece_filter(
                    spec.model_copy(update=field), "1", "view", "formSearchCriteria:j_idt4", "1"
                )
    async with PublicHTTP(Settings(environment="cloud")) as client:
        with pytest.raises(CollectionError):
            await client.get(ISG_SEARCH, spec)


def test_require_matching_form_and_complete_count():
    for form in (FORM.replace("Greece", "Italy"), FORM.replace("/jobs/search/", "/jobs/save/")):
        with pytest.raises(ValueError):
            greece_selection(
                httpx.Response(200, text=form, request=httpx.Request("GET", ISG_SEARCH + "?dswid=-123"))
            )
    for rows, total in (("", 0), (CARD, 2), (CARD + CARD, 2), (CARD.replace("Greece", "Spain"), 1)):
        with pytest.raises(ValueError):
            search_results(results(rows, total))
    assert not search_results(
        results('<tr class="ui-datatable-empty-message"><td>No records</td></tr>', 0)
    ).postings
