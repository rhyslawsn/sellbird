"""Rotating searches, "best ..." lists and directory re-reads (company_search.py, patch_search.py)."""

from types import SimpleNamespace

import pytest

from sellbird import company_search as cs


class Scout:
    max_queries = 3

    def __init__(self, results, pages):
        self.settings, self.known, self.results, self.pages = {}, {"known.com"}, results, pages
        self.asked, self._queries_this_cycle, self._seen_domains = [], 0, set()
        self.config = SimpleNamespace(icp=SimpleNamespace(geography=["United States", "Canada"]))
        self.state = SimpleNamespace(get_setting=self._get, set_setting=self._set,
                                     company_exists=self._exists)

    async def _get(self, key, default=""):
        return self.settings.get(key, default)

    async def _set(self, key, value):
        self.settings[key] = value

    async def _exists(self, domain):
        return domain in self.known

    async def _web_search(self, query):
        self.asked.append(query)
        self._queries_this_cycle += 1
        return [(u, "") for u in self.results]

    async def _fetch(self, url, **kw):
        return SimpleNamespace(text=self.pages[url]) if url in self.pages else None

    async def _scrape_company_info(self, domain):
        return {}

    def _extract_domain(self, url):
        return url.split("/")[2]

    def _is_candidate_domain(self, domain):
        return domain not in self._seen_domains

    def _domain_to_name(self, domain):
        return domain


@pytest.mark.asyncio
async def test_a_best_list_gives_its_brands_and_the_next_cycle_moves_on():
    links = "".join(f'<a href="https://{h}/x">Brand</a>' for h in
                    ("onesauce.com", "twosauce.com", "known.com", "amzn.to", "threesauce.com"))
    url = "https://publisher.com/best-hot-sauce"
    scout = Scout([url], {url: f"<article>{links}</article>"})
    found = await cs.find(scout)
    assert [c["domain"] for c in found] == ["onesauce.com", "twosauce.com", "threesauce.com"]
    assert scout.asked[0] == "best hot sauce"
    first = list(scout.asked)
    scout.asked, scout._queries_this_cycle = [], 0
    await cs.find(scout)
    assert len(first) == len(scout.asked) == 3 and not set(first) & set(scout.asked)


def test_every_shape_and_country_is_covered():
    every = cs.queries(["United States", "Canada"])
    assert {"best cider", "best cider brands Canada", "cider company United States"} <= set(every)
    assert len(every) == len(set(every))


@pytest.mark.asyncio
async def test_directory_pages_are_reread_only_when_due(tmp_path, monkeypatch):
    from sellbird.collectors import discover
    from sellbird.collectors.pages_source import save_pages

    runs = []

    async def fake(state, config, provider, queries=None, **kw):
        runs.append((provider, [q.term for q in queries]))
        return SimpleNamespace(new_companies=2)

    monkeypatch.setattr(discover, "run_discovery", fake)
    save_pages(tmp_path, [{"url": "https://example.com/members", "note": ""}])
    scout = Scout([], {})
    scout.state.db_path = str(tmp_path / "sellbird.db")
    await cs.reread_directories(scout)
    await cs.reread_directories(scout)
    assert runs == [("pages", ["https://example.com/members"])]


def test_bing_result_links_are_unwrapped():
    import base64

    packed = base64.urlsafe_b64encode(b"https://onesauce.com/shop").decode().rstrip("=")
    assert cs.unwrap(f"https://www.bing.com/ck/a?!&&p=x&u=a1{packed}&ntb=1") == "https://onesauce.com/shop"
    assert cs.unwrap("https://onesauce.com/ck/a?u=zz") == "https://onesauce.com/ck/a?u=zz"


@pytest.mark.asyncio
async def test_a_best_article_with_no_list_does_not_add_the_publisher():
    scout = Scout(["https://magazine.com/best-hot-sauce", "https://saucebrand.com/"], {})
    scout.max_queries = 1
    assert [c["domain"] for c in await cs.find(scout)] == ["saucebrand.com"]
